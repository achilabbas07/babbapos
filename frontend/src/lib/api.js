import axios from "axios";
import {
  CONNECTIVITY_PROBE_INTERVAL_MS,
  CONNECTIVITY_PROBE_TIMEOUT_MS,
  recordNetworkFailure,
  recordNetworkSuccess,
  setConnectivityProbe,
} from "./connectivity";

const backendUrl = process.env.REACT_APP_BACKEND_URL?.trim().replace(/\/+$/, "");
const LOCAL_HOSTNAMES = ["localhost", "127.0.0.1", "::1", "[::1]"];
const isLocalHostname = (hostname) => LOCAL_HOSTNAMES.includes(hostname.toLowerCase());
const isLocalBackendUrl = (url) => /^https?:\/\/(?:localhost|127\.0\.0\.1|\[::1\])(?::\d+)?(?:\/|$)/i.test(url);

export const getBackendConfigError = (url, frontendHostname) => {
  if (!url) {
    return "Backend belum dikonfigurasi. Isi REACT_APP_BACKEND_URL di frontend/.env atau environment hosting, lalu jalankan ulang aplikasi.";
  }
  if (frontendHostname && !isLocalHostname(frontendHostname) && isLocalBackendUrl(url)) {
    return "Backend produksi masih diarahkan ke localhost. Atur REACT_APP_BACKEND_URL ke origin backend produksi di environment hosting, lalu deploy ulang.";
  }
  return "";
};

const frontendHostname = typeof window === "undefined" ? "" : window.location.hostname;
export const backendConfigError = getBackendConfigError(backendUrl, frontendHostname);

export const api = axios.create({
  baseURL: backendUrl ? `${backendUrl}/api` : "",
});

api.interceptors.request.use((cfg) => {
  if (backendConfigError) return Promise.reject(new Error(backendConfigError));
  const token = localStorage.getItem("pos_token");
  if (token) cfg.headers.Authorization = `Bearer ${token}`;
  return cfg;
});

api.interceptors.response.use(
  (r) => {
    // Server menjawab -> aplikasi TIDAK offline (indikator + proyeksi data
    // offline memakai sumber kebenaran yang sama, lihat `connectivity.js`).
    recordNetworkSuccess();
    return r;
  },
  (err) => {
    const url = err.config?.url || "";
    const isPinCheck = url.includes("/auth/login") || url.endsWith("/login") || url.includes("/auth/verify-admin") || url.endsWith("/void");
    if (err.response?.status === 401 && !isPinCheck) {
      localStorage.removeItem("pos_token");
      window.dispatchEvent(new Event("pos-logout"));
    }
    // Pembatalan request (AbortController) bukan bukti gangguan jaringan.
    const canceled = err.name === "CanceledError" || err.name === "AbortError" || err.code === "ERR_CANCELED";
    if (!canceled) recordNetworkFailure();
    return Promise.reject(err);
  }
);

// Probe pemulihan status: saat aplikasi dianggap offline, `connectivity.js`
// memanggil endpoint `/ping` yang sangat ringan. Bila berhasil, status kembali
// "online" tanpa menunggu event `online` (yang sering tidak muncul di WebView
// Android/Capacitor).
setConnectivityProbe(() => api.get("/ping", { timeout: CONNECTIVITY_PROBE_TIMEOUT_MS }));

// Probe pertama setelah jeda satu interval (bukan segera) agar aplikasi tidak
// menghujani server pada saat start.
export const CONNECTIVITY_PROBE_DELAY_MS = CONNECTIVITY_PROBE_INTERVAL_MS;

export const NETWORK_ERROR_MESSAGE =
  "Tidak dapat terhubung ke server POS. Periksa koneksi internet dan coba lagi.";

// Deteksi kegagalan jaringan "gaya fetch". Panggilan `fetch()` yang gagal
// (offline / DNS / CORS / server tak terjangkau) TIDAK mengembalikan HTTP
// response, melainkan melempar `TypeError` dengan pesan:
//   - "Failed to fetch"      -> Chromium/Firefox (juga klien Supabase, yang
//                               membungkusnya jadi { message: "TypeError: Failed to fetch" })
//   - "Load failed"          -> Safari/WebKit
//   - "fetch failed"         -> Node/undici
// Error seperti ini tidak punya `response`, jadi harus dikenali sebagai
// gangguan jaringan — bukan error validasi bisnis dari server (4xx/5xx).
export function isFetchNetworkError(e) {
  if (!e || e.response) return false; // server menjawab -> bukan kegagalan jaringan
  const name = String(e.name || "");
  const message = String(e.message || "");
  if (name === "TypeError" && /load failed|failed to fetch|fetch failed/i.test(message)) return true;
  return /load failed|failed to fetch|fetch failed/i.test(message);
}

// True bila request gagal karena gangguan jaringan (server tak terjangkau /
// timeout / perangkat offline), BUKAN karena respons bisnis dari server
// (4xx/5xx). Dipakai untuk memisahkan "simpan ke antrean offline" dari error
// validasi biasa.
export function isNetworkError(e) {
  if (!e) return true;
  if (e.response) return false; // server menjawab -> bukan kegagalan jaringan
  if (isFetchNetworkError(e)) return true; // TypeError: Failed to fetch, dll.
  if (typeof navigator !== "undefined" && navigator.onLine === false) return true; // perangkat offline
  return true; // "Network Error" / timeout / tanpa respons
}

export function errMsg(e) {
  const data = e?.response?.data;
  const detail = data?.error ?? data?.detail;
  const stage = typeof data?.stage === "string" ? ` (${data.stage})` : "";
  if (detail == null) {
    // Kegagalan jaringan apa pun (termasuk `TypeError: Failed to fetch` dari
    // klien Supabase / fetch) ditampilkan dengan pesan ramah, bukan pesan
    // teknis mentah.
    if (e?.message === "Network Error" || isFetchNetworkError(e)) return NETWORK_ERROR_MESSAGE;
    return e?.message || "Terjadi kesalahan. Silakan coba lagi.";
  }
  if (typeof detail === "string") return `${detail}${stage}`;
  if (Array.isArray(detail)) return `${detail.map((d) => (d && typeof d.msg === "string" ? d.msg : JSON.stringify(d))).join(" ")}${stage}`;
  if (typeof detail.message === "string") return `${detail.message}${stage}`;
  if (typeof detail.msg === "string") return `${detail.msg}${stage}`;
  return `${String(detail)}${stage}`;
}

export function errorCode(e) {
  const data = e?.response?.data;
  const detail = data?.error ?? data?.detail;
  if (detail && typeof detail === "object" && !Array.isArray(detail)) {
    return detail.code || data?.code || "";
  }
  return data?.code || "";
}

const rpFmt = new Intl.NumberFormat("id-ID", { maximumFractionDigits: 0 });
const numFmt = new Intl.NumberFormat("id-ID", { maximumFractionDigits: 2 });
export const rp = (v) => {
  const amount = typeof v === "number"
    ? v
    : typeof v === "string" && v.trim() !== ""
      ? Number(v)
      : Number.NaN;
  return `Rp ${rpFmt.format(Number.isFinite(amount) ? amount : 0)}`;
};
export const num = (v) => numFmt.format(v || 0);
export const itemName = (i) => i.variantName || i.productName;
export const itemKey = (i) => `${i.productId}:${i.variantId ?? ""}`;
export const fmtDate = (iso) => (iso ? new Date(iso).toLocaleString("id-ID", { dateStyle: "medium", timeStyle: "short" }) : "-");
export const fmtTime = (iso) => (iso ? new Date(iso).toLocaleTimeString("id-ID", { hour: "2-digit", minute: "2-digit" }) : "-");

export const toDateStr = (d) => {
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
};
export const todayStr = () => toDateStr(new Date());
export const daysAgoStr = (n) => toDateStr(new Date(Date.now() - n * 86400000));
export const dayRange = (from, to) => {
  const end = new Date(`${to}T00:00:00`);
  end.setDate(end.getDate() + 1);
  return { start: new Date(`${from}T00:00:00`).toISOString(), end: end.toISOString() };
};
export const dateToIso = (d) => (d ? new Date(`${d}T12:00:00`).toISOString() : null);

// Warkop Babba mencatat waktu pada kalender bisnis WITA (Asia/Makassar, UTC+8,
// tanpa DST). Perangkat pengguna bisa di-set ke zona lain, jadi jam dinding WITA
// dihitung dari instant UTC + 8 jam, BUKAN dari waktu lokal perangkat.
export const WITA_OFFSET_MS = 8 * 60 * 60 * 1000;

// Tanggal kalender WITA (YYYY-MM-DD) yang tidak bergantung zona waktu
// perangkat. Dipakai untuk nilai default filter tanggal (mis. Laporan Arus
// Kas) agar tidak bergeser satu hari ketika perangkat memakai zona lain.
export const witaDateStr = (value = new Date()) => {
  const base = value instanceof Date ? value.getTime() : Date.parse(value);
  if (!Number.isFinite(base)) return "";
  const wita = new Date(base + WITA_OFFSET_MS);
  const pad = (n) => String(n).padStart(2, "0");
  return `${wita.getUTCFullYear()}-${pad(wita.getUTCMonth() + 1)}-${pad(wita.getUTCDate())}`;
};

export const witaTodayStr = () => witaDateStr(new Date());

// Tanggal pertama bulan berjalan menurut kalender WITA.
export const witaFirstOfMonthStr = (value = new Date()) => {
  const today = witaDateStr(value);
  return today ? `${today.slice(0, 7)}-01` : "";
};

// Timestamp ISO ber-offset WITA (+08:00) untuk penginputan yang hanya memilih
// TANGGAL (tanpa jam). Tanggal kalender diambil dari `dateStr` (YYYY-MM-DD),
// sedangkan jam/menit/detik diambil dari WAKTU SAAT INI (jam dinding WITA).
//
// Ini menggantikan `dateToIso` pada form Pengeluaran yang dulu memakai
// `T12:00:00` hardcoded, sehingga pengeluaran selalu tercatat jam 12:00. Tanggal
// kalender tetap sama, jadi `entry_date` jurnal dan laporan per tanggal tidak
// berubah -- hanya jam penginputan yang kini aktual.
export const dateTimeToIso = (dateStr, now = new Date()) => {
  const pad = (n) => String(n).padStart(2, "0");
  const wita = new Date(now.getTime() + WITA_OFFSET_MS);
  const day = /^\d{4}-\d{2}-\d{2}$/.test(String(dateStr))
    ? dateStr
    : `${wita.getUTCFullYear()}-${pad(wita.getUTCMonth() + 1)}-${pad(wita.getUTCDate())}`;
  return `${day}T${pad(wita.getUTCHours())}:${pad(wita.getUTCMinutes())}:${pad(wita.getUTCSeconds())}+08:00`;
};

export const ROLE_LABEL = { admin: "Admin", kasir: "Kasir", waiter: "Waiter" };
export const PRODUCT_TYPE_LABEL = { both: "Dine In & Takeaway", dine_in: "Dine In saja", takeaway: "Takeaway saja" };
