// Helper MURNI (tanpa React/Supabase/axios) untuk fitur "Chat Meja" (QR):
// bantuan cepat + chat singkat dua arah antara pelanggan dan petugas
// (kasir/waiter/admin).
//
// Modul ini hanya berisi logika tampilan/normalisasi: TIDAK menyentuh skema
// tabel `tables`, alur meja yang sudah ada, struk/printer, laporan tutup shift,
// void, diskon pembelian, maupun jurnal keuangan.

// Aturan sesi: satu sesi berlaku TEPAT 5 menit sejak dibuka dan TIDAK
// diperpanjang setiap ada pesan masuk (menjaga beban server/DB tetap ringan).
export const SESSION_MINUTES = 5;
export const SESSION_MS = SESSION_MINUTES * 60 * 1000;

// Batas panjang pesan (sama dengan validasi backend).
export const MAX_MESSAGE_LENGTH = 160;

// Preset bantuan cepat (semua <= 160 karakter) yang bisa dikirim pelanggan
// dengan satu ketukan.
export const QUICK_HELP_PRESETS = [
  "Permisi, tolong bantu kami di meja ini.",
  "Minta menu / daftar pesanan.",
  "Minta tambah alat makan.",
  "Minta tisu / air putih.",
  "Minta bill / mau bayar.",
  "Pesanan kami belum datang.",
];

// Jawaban cepat untuk PETUGAS (kasir/pelayan/admin): sekali ketuk langsung
// dikirim / diisikan ke kolom balas. Semua <= 160 karakter (batas backend).
export const STAFF_QUICK_REPLIES = [
  "Ok, silakan tunggu ya...",
  "Baik, pelayan segera ke meja Anda.",
  "Orderan sedang disiapkan.",
  "Pesanan sebentar lagi diantar ke meja.",
  "Maaf, stok lagi kosong.",
  "Baik, permintaan Anda segera diantar.",
];

/** Path halaman chat pelanggan dari token meja PERMANEN. */
export const buildTableChatPath = (token) => (token ? `/t/${String(token).trim()}` : "");

/**
 * URL penuh halaman chat meja (dipakai untuk isi QR code).
 * @param {string} token token meja permanen
 * @param {string} [origin] origin aplikasi (default window.location.origin)
 */
export const buildTableChatUrl = (token, origin) => {
  const path = buildTableChatPath(token);
  if (!path) return "";
  const base = origin ?? (typeof window !== "undefined" ? window.location.origin : "");
  return base ? `${String(base).replace(/\/+$/, "")}${path}` : path;
};

/** Ambil token dari path `/t/<token>`; mengembalikan "" bila tidak cocok. */
export const parseTableChatToken = (pathname) => {
  const match = /^\/t\/([^/?#]+)\/?$/.exec(String(pathname || ""));
  return match ? decodeURIComponent(match[1]) : "";
};

/** Sisa waktu sesi dalam detik (>= 0). 0 berarti sudah berakhir. */
export const remainingSeconds = (expiresAt, now = Date.now()) => {
  const end = new Date(expiresAt).getTime();
  if (!Number.isFinite(end)) return 0;
  return Math.max(0, Math.floor((end - now) / 1000));
};

/** Format sisa waktu menjadi "M:SS" untuk hitung mundur. */
export const formatCountdown = (seconds) => {
  const total = Math.max(0, Math.floor(Number(seconds) || 0));
  const minutes = Math.floor(total / 60);
  const secs = total % 60;
  return `${minutes}:${String(secs).padStart(2, "0")}`;
};

/**
 * True bila sesi masih aktif (status "open" DAN belum lewat `expires_at`).
 * @param {object|null} session
 * @param {number} [now] epoch ms
 */
export const isSessionActive = (session, now = Date.now()) => {
  if (!session || session.status !== "open") return false;
  if (!session.expires_at) return true;
  return remainingSeconds(session.expires_at, now) > 0;
};

/** Normalisasi respons sesi chat dari API menjadi bentuk yang aman dipakai UI. */
export const normalizeSession = (session) => {
  if (!session || typeof session !== "object") return null;
  return {
    id: session.id || session._id || "",
    tableId: session.tableId || "",
    tableName: session.tableName || "",
    status: session.status || "open",
    opened_at: session.opened_at || "",
    expires_at: session.expires_at || "",
    closed_at: session.closed_at || null,
    closed_by: session.closed_by || "",
    last_message: session.last_message || "",
    last_message_at: session.last_message_at || null,
    last_sender: session.last_sender || "",
    unread_count: Number(session.unread_count) || 0,
    message_count: Number(session.message_count) || 0,
  };
};

/** Normalisasi daftar pesan chat (urutan tetap sesuai `_id`/`created_at`). */
export const normalizeMessages = (messages) => {
  const list = Array.isArray(messages) ? messages : [];
  return list
    .filter((m) => m && typeof m === "object")
    .map((m) => ({
      id: m.id || m._id || "",
      sessionId: m.sessionId || "",
      tableId: m.tableId || "",
      sender: m.sender === "staff" ? "staff" : "customer",
      senderName: m.senderName || (m.sender === "staff" ? "Petugas" : "Pelanggan"),
      body: m.body || "",
      created_at: m.created_at || "",
    }))
    .sort((a, b) => {
      if (a.id && b.id) return a.id < b.id ? -1 : a.id > b.id ? 1 : 0;
      return new Date(a.created_at) - new Date(b.created_at);
    });
};

/**
 * Gabungkan pesan lama dengan pesan baru tanpa duplikat (idempoten).
 * Dipakai agar pemuatan berkala / realtime tidak menggandakan pesan.
 */
export const mergeMessages = (existing, incoming) => {
  const byId = new Map();
  for (const msg of normalizeMessages(existing)) byId.set(msg.id, msg);
  for (const msg of normalizeMessages(incoming)) byId.set(msg.id, msg);
  return [...byId.values()].sort((a, b) => {
    if (a.id && b.id) return a.id < b.id ? -1 : a.id > b.id ? 1 : 0;
    return new Date(a.created_at) - new Date(b.created_at);
  });
};

/** Potong teks pesan agar tidak melebihi batas karakter. */
export const clampMessage = (text, max = MAX_MESSAGE_LENGTH) => String(text ?? "").slice(0, max);

/** Validasi ringan pesan sebelum dikirim. Mengembalikan pesan error atau "". */
export const validateMessage = (text, max = MAX_MESSAGE_LENGTH) => {
  const trimmed = String(text ?? "").trim();
  if (!trimmed) return "Pesan tidak boleh kosong.";
  if (trimmed.length > max) return `Pesan maksimal ${max} karakter.`;
  return "";
};

/**
 * Deteksi pesan pelanggan yang BARU & BELUM ditangani (untuk notifikasi bunyi).
 *
 * Aturan:
 *  - hanya pesan dari pelanggan (`sender === "customer"`),
 *  - hanya sesi yang masih aktif,
 *  - pesan harus lebih baru dari `lastSeenAt` (waktu tangani terakhir),
 *  - pesan yang sudah ada di `seenIds` diabaikan (mencegah bunyi berulang).
 *
 * @returns {Array} daftar pesan pelanggan yang baru
 */
export const selectNewCustomerMessages = (messages, { seenIds, lastSeenAt, now = Date.now() } = {}) => {
  const seen = seenIds instanceof Set ? seenIds : new Set(seenIds || []);
  const threshold = Number(lastSeenAt) || 0;
  return normalizeMessages(messages).filter((msg) => {
    if (msg.sender !== "customer") return false;
    if (seen.has(msg.id)) return false;
    const created = new Date(msg.created_at).getTime();
    if (Number.isFinite(created) && created <= threshold) return false;
    return created <= now;
  });
};

/** Label status sesi untuk tampilan petugas. */
export const sessionStatusLabel = (session, now = Date.now()) => {
  if (!session) return "Tidak ada sesi";
  if (session.status !== "open") return "Selesai";
  return isSessionActive(session, now) ? "Aktif" : "Kedaluwarsa";
};
