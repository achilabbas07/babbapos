// Penomoran nomor urut pesanan + periode reset (Harian/Mingguan/Bulanan/Tahunan).
//
// Modul ini MURNI (tanpa React/DOM/axios) agar logika kalender WITA dan
// pembentukan nomor urut dapat diuji tanpa merender UI atau memanggil server.
//
// Sumber nomor urut (online) adalah endpoint backend `POST /queue-number`, yang
// memakai counter terpisah per periode di tabel `counters` (kunci
// `QUEUE-<kunci periode>`). Frontend hanya mengirim pilihan / membaca periode
// aktif lalu menyimpan nilai `queueNumber` apa adanya ke bill/transaksi, jadi
// nomor yang tersimpan SAMA dengan yang dicetak pada struk Dapur maupun Kasir.

// Pilihan periode reset yang sah — harus sinkron dengan `QUEUE_RESET_PERIODS`
// di `backend/core.py` dan kolom `queueResetPeriod` pada tabel `app_profile`.
export const QUEUE_RESET_PERIODS = ["daily", "weekly", "monthly", "yearly"];
export const DEFAULT_QUEUE_RESET_PERIOD = "daily";

export const QUEUE_RESET_PERIOD_OPTIONS = [
  { value: "daily", label: "Harian", hint: "Nomor urut kembali ke 1 setiap pergantian hari (WITA)." },
  { value: "weekly", label: "Mingguan", hint: "Nomor urut kembali ke 1 setiap awal pekan (Senin, WITA)." },
  { value: "monthly", label: "Bulanan", hint: "Nomor urut kembali ke 1 setiap awal bulan (WITA)." },
  { value: "yearly", label: "Tahunan", hint: "Nomor urut kembali ke 1 setiap awal tahun (WITA)." },
];

const WITA_OFFSET_MS = 8 * 60 * 60 * 1000; // Asia/Makassar, UTC+8 tanpa DST.
const pad2 = (n) => String(n).padStart(2, "0");

/** Normalisasi pilihan periode reset (default `daily`). */
export const normalizeQueueResetPeriod = (value) => {
  const text = String(value ?? "").trim().toLowerCase();
  return QUEUE_RESET_PERIODS.includes(text) ? text : DEFAULT_QUEUE_RESET_PERIOD;
};

/** Label Indonesia untuk sebuah periode reset. */
export const queueResetPeriodLabel = (value) =>
  QUEUE_RESET_PERIOD_OPTIONS.find((o) => o.value === normalizeQueueResetPeriod(value))?.label || "Harian";

/** Bagian kalender WITA (tahun/bulan/hari) dari sebuah instant. */
const witaParts = (now = new Date()) => {
  const base = now instanceof Date ? now.getTime() : new Date(now).getTime();
  const wita = new Date((Number.isFinite(base) ? base : Date.now()) + WITA_OFFSET_MS);
  return { year: wita.getUTCFullYear(), month: wita.getUTCMonth() + 1, day: wita.getUTCDate(), weekday: wita.getUTCDay() };
};

/** Kunci periode (kalender WITA) yang membuat nomor urut ulang di batasnya. */
export const queueResetPeriodKey = (period, now = new Date()) => {
  const normalized = normalizeQueueResetPeriod(period);
  const { year, month, day, weekday } = witaParts(now);
  if (normalized === "weekly") {
    // Pekan ISO: Senin = hari pertama. Geser tanggal mundur ke Senin terdekat.
    const mondayOffset = (weekday + 6) % 7;
    const monday = new Date(Date.UTC(year, month - 1, day) - mondayOffset * 86400000);
    const thursday = new Date(monday.getTime() + 3 * 86400000); // Kamis pekan yang sama
    const firstThursday = new Date(Date.UTC(thursday.getUTCFullYear(), 0, 4));
    const firstMonday = new Date(firstThursday.getTime() - ((firstThursday.getUTCDay() + 6) % 7) * 86400000);
    const week = Math.floor((monday.getTime() - firstMonday.getTime()) / (7 * 86400000)) + 1;
    return `${monday.getUTCFullYear()}W${pad2(week)}`;
  }
  if (normalized === "monthly") return `${year}${pad2(month)}`;
  if (normalized === "yearly") return `${year}`;
  return `${year}${pad2(month)}${pad2(day)}`;
};

// Penanda kunci periode terakhir yang terlihat di perangkat ini. Dipakai untuk
// mendeteksi pergantian periode saat OFFLINE (tanpa server), sehingga nomor
// urut lokal tidak "menyambung" nomor lama dari periode sebelumnya.
const STORAGE_KEY = "pos_queue_period_key";
let memoryKey = null; // dipakai bila localStorage tidak tersedia

const readStoredKey = () => {
  try {
    return window.localStorage.getItem(STORAGE_KEY);
  } catch {
    return memoryKey;
  }
};

const writeStoredKey = (key) => {
  memoryKey = key;
  try {
    window.localStorage.setItem(STORAGE_KEY, key);
  } catch {
    /* penyimpanan tidak tersedia — cukup simpan di memori */
  }
};

// Counter fallback per periode (dipakai saat server/Supabase tak terjangkau).
let localSeq = 0;

/**
 * Nomor urut fallback saat server tak terjangkau (offline).
 *
 * Hanya dipakai untuk dokumen yang MASUK ANTREAN offline; saat antrean dikirim
 * ulang, server tetap mengganti dengan nomor otoritatifnya. Nomor direset ke 1
 * saat kunci periode (kalender WITA) berubah, mengikuti pengaturan aktif.
 */
export const nextLocalQueueNumber = (period, now = new Date()) => {
  const key = queueResetPeriodKey(period, now);
  if (readStoredKey() !== key) {
    localSeq = 0;
  }
  writeStoredKey(key);
  localSeq = Math.max(localSeq + 1, 1);
  return localSeq;
};

/** Mengosongkan counter fallback (dipakai pengujian agar tiap kasus terisolasi). */
export const __resetLocalQueueCounter = () => {
  localSeq = 0;
  memoryKey = null;
};
