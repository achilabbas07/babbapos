// Perhitungan MURNI untuk notifikasi chat meja (tanpa React / tanpa jaringan).
//
// Dipisahkan dari hook `useTableChatAlert` supaya bisa diuji langsung dengan
// Jest, dan supaya aturan berikut terjamin lewat tes:
//  1. Muat pertama (baseline) TIDAK memicu bunyi -> memuat riwayat lama tidak
//     berbunyi.
//  2. Balasan petugas menol-kan `unread_count` -> tidak pernah memicu bunyi.
//  3. Sesi baru tanpa pesan pelanggan (`unread_count` = 0) tidak memicu bunyi.
//  4. Hanya pesan pelanggan BARU (unread bertambah) yang memicu bunyi.

/** Jumlah total pesan pelanggan yang belum ditangani dari daftar sesi aktif. */
export const countUnreadChats = (sessions) =>
  (Array.isArray(sessions) ? sessions : []).reduce(
    (sum, session) => sum + Math.max(0, Number(session?.unread_count) || 0),
    0,
  );

/** Peta `sessionId -> unread_count` untuk mendeteksi pesan pelanggan BARU. */
export const unreadBySession = (sessions) =>
  Object.fromEntries(
    (Array.isArray(sessions) ? sessions : []).map((session) => [
      session?.id || "",
      Math.max(0, Number(session?.unread_count) || 0),
    ]),
  );

/**
 * Deteksi sesi yang jumlah pesan belum ditanganinya BERTAMBAH dibanding snapshot
 * sebelumnya. Dipakai untuk memicu bunyi notifikasi.
 */
export const detectNewCustomerChats = (previous, current) => {
  const out = [];
  for (const [id, unread] of Object.entries(current || {})) {
    const before = Number(previous?.[id] ?? 0);
    if (unread > before) out.push(id);
  }
  return out;
};

/**
 * Ringkas seluruh aturan notifikasi menjadi satu keputusan.
 *
 * @param {object|null} previous snapshot `sessionId -> unread` sebelumnya
 *   (`null` = belum ada baseline -> muat pertama, TIDAK berbunyi)
 * @param {object} current snapshot `sessionId -> unread` saat ini
 * @returns {{ alert: boolean, sessionIds: string[], unreadCount: number }}
 */
export const evaluateChatAlert = (previous, current) => {
  const unreadCount = Object.values(current || {}).reduce(
    (sum, value) => sum + Math.max(0, Number(value) || 0),
    0,
  );
  if (previous === null || previous === undefined) {
    return { alert: false, sessionIds: [], unreadCount };
  }
  const sessionIds = detectNewCustomerChats(previous, current);
  return { alert: sessionIds.length > 0, sessionIds, unreadCount };
};
