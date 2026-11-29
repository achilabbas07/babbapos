// Notifikasi bunyi untuk chat meja baru (sisi operasional).
//
// Persyaratan:
//  - Bunyi SINGKAT setiap ada pesan pelanggan BARU yang belum ditangani.
//  - TIDAK berbunyi saat memuat riwayat lama atau saat petugas mengirim balasan.
//  - Ada tombol Suara Aktif / Nonaktif (preferensi disimpan di localStorage).
//  - Menangani browser/WebView yang memblokir autoplay audio sebelum interaksi
//    pengguna: audio "dibuka" pada gestur pertama (klik/sentuh), lalu bunyi
//    diizinkan setelahnya.
//  - Ada jeda minimal antar-bunyi (2-3 detik) supaya tidak berbunyi berulang.
//
// Modul ini hanya memakai Web Audio API (tanpa aset suara) dan TIDAK menyentuh
// struk/printer, laporan tutup shift, void, diskon pembelian, maupun jurnal.

export const CHAT_SOUND_STORAGE_KEY = "babbapos.chat.sound";

// Jeda minimal antar-bunyi (ms) — mencegah bunyi bertubi-tubi.
export const CHAT_SOUND_MIN_INTERVAL_MS = 2500;

// Dua nada pendek (Hz) agar terdengar jelas namun tidak mengganggu.
const ALERT_TONES = [880, 1180];

/** True bila suara chat aktif. Default: aktif. */
export const readChatSoundEnabled = (storage) => {
  try {
    const store = storage ?? (typeof window !== "undefined" ? window.localStorage : null);
    if (!store) return true;
    const raw = store.getItem(CHAT_SOUND_STORAGE_KEY);
    if (raw === null) return true;
    return raw === "1" || raw === "true";
  } catch {
    return true;
  }
};

/** Simpan preferensi suara chat. */
export const writeChatSoundEnabled = (enabled, storage) => {
  try {
    const store = storage ?? (typeof window !== "undefined" ? window.localStorage : null);
    if (!store) return;
    store.setItem(CHAT_SOUND_STORAGE_KEY, enabled ? "1" : "0");
  } catch {
    // Preferensi bersifat nice-to-have; abaikan error storage/quota.
  }
};

/**
 * Factory notifikasi bunyi. Menyimpan status AudioContext + waktu bunyi terakhir
 * sehingga bisa diuji tanpa browser (dengan menyuntikkan `createContext`).
 *
 * @param {{
 *   createContext?: () => any,
 *   now?: () => number,
 *   minIntervalMs?: number,
 * }} [options]
 */
export const createChatAlerter = (options = {}) => {
  const now = typeof options.now === "function" ? options.now : () => Date.now();
  const minIntervalMs = Number(options.minIntervalMs) || CHAT_SOUND_MIN_INTERVAL_MS;
  const createContext = options.createContext
    || (typeof window !== "undefined"
      ? () => {
        const Ctor = window.AudioContext || window.webkitAudioContext;
        return Ctor ? new Ctor() : null;
      }
      : () => null);

  let ctx = null;
  let lastPlayedAt = 0;
  let unlocked = false;

  const getContext = () => {
    if (ctx) return ctx;
    try {
      ctx = createContext();
    } catch {
      ctx = null;
    }
    return ctx;
  };

  /** Buka audio pada gestur pertama pengguna (mengatasi autoplay terblokir). */
  const prime = () => {
    const context = getContext();
    if (!context) return false;
    try {
      if (context.state === "suspended" && typeof context.resume === "function") {
        Promise.resolve(context.resume()).catch(() => {});
      }
      unlocked = true;
      return true;
    } catch {
      return false;
    }
  };

  const playTone = (context, frequency, startAt, duration) => {
    const osc = context.createOscillator();
    const gain = context.createGain();
    osc.type = "sine";
    osc.frequency.value = frequency;
    gain.gain.setValueAtTime(0.0001, startAt);
    gain.gain.exponentialRampToValueAtTime(0.18, startAt + 0.02);
    gain.gain.exponentialRampToValueAtTime(0.0001, startAt + duration);
    osc.connect(gain);
    gain.connect(context.destination);
    osc.start(startAt);
    osc.stop(startAt + duration + 0.02);
  };

  /**
   * Mainkan bunyi notifikasi singkat.
   * @returns {boolean} true bila bunyi dimainkan (tidak dijeda throttle & audio siap)
   */
  const play = () => {
    const ts = now();
    if (ts - lastPlayedAt < minIntervalMs) return false;
    const context = getContext();
    if (!context) return false;
    try {
      if (context.state === "suspended") {
        // Coba buka; bila browser masih memblokir (belum ada gestur) kita batalkan
        // bunyi kali ini dan biarkan `prime()` membuka pada interaksi berikutnya.
        if (!unlocked) {
          prime();
          if (context.state === "suspended") return false;
        } else if (typeof context.resume === "function") {
          Promise.resolve(context.resume()).catch(() => {});
        }
      }
      const startAt = context.currentTime + 0.01;
      ALERT_TONES.forEach((freq, index) => {
        playTone(context, freq, startAt + index * 0.12, 0.1);
      });
      lastPlayedAt = ts;
      return true;
    } catch {
      return false;
    }
  };

  return {
    prime,
    play,
    isUnlocked: () => unlocked,
    lastPlayedAt: () => lastPlayedAt,
    resetThrottle: () => { lastPlayedAt = 0; },
  };
};

// Alerter tunggal untuk aplikasi (dibuka pada gestur pertama di Layout).
export const chatAlerter = createChatAlerter();
