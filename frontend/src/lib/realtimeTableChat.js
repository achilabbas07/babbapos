import { supabase } from "../supabaseClient";

// Sinkronisasi real-time SESI chat meja via Supabase Realtime.
// Menu "Chat Meja" di sisi operasional langsung melihat sesi/percakapan baru
// tanpa refresh manual. Best-effort: bila Supabase belum dikonfigurasi atau
// tabel belum dipublikasikan ke Realtime, pemanggil jatuh ke polling berkala.
export const TABLE_CHAT_REALTIME_CHANNEL = "table-chat-realtime";

// Interval polling cadangan (ms) bila Realtime tidak tersedia/bermasalah
// (mis. tabel belum dipublikasikan ke `supabase_realtime`).
export const TABLE_CHAT_FALLBACK_POLL_MS = 15000;

// Interval polling cadangan yang LEBIH RAPAT saat halaman/tab chat sedang
// aktif di depan mata pengguna. Realtime tetap sumber utama; ini hanya jaring
// pengaman agar tampilan tidak "beku" bila channel sempat terputus.
export const TABLE_CHAT_ACTIVE_POLL_MS = 4000;

/**
 * Interval polling cadangan adaptif (ms).
 * - Realtime sehat ATAU tab disembunyikan -> santai (hemat kuota).
 * - Realtime bermasalah & tab aktif di depan mata -> rapat.
 *
 * @param {{ realtimeHealthy?: boolean, visible?: boolean }} [state]
 * @returns {number}
 */
export const nextFallbackPollMs = ({ realtimeHealthy = false, visible = true } = {}) =>
  realtimeHealthy || !visible ? TABLE_CHAT_FALLBACK_POLL_MS : TABLE_CHAT_ACTIVE_POLL_MS;

// Penghitung topik channel UNIK (lihat penjelasan di realtimeOpenBills.js):
// mencegah error "cannot add 'postgres_changes' callbacks ... after 'subscribe()'"
// pada React StrictMode / re-render / reconnect.
let channelTopicSequence = 0;
const uniqueChannelTopic = (base) => `${base}-${++channelTopicSequence}`;

/**
 * Berlangganan perubahan tabel `public.chat_sessions` dan `public.chat_messages`.
 *
 * Setiap perubahan baris diteruskan ke `onChange` bersama konteks tabelnya
 * (`{ table, eventType, payload }`) supaya konsumen dapat membedakan perubahan
 * SESI (status / jumlah belum ditangani) dari PESAN baru, dan — bila perlu —
 * langsung membaca `payload.new` tanpa menunggu refetch.
 *
 * @param {(change: { table: "chat_sessions"|"chat_messages", eventType: string, payload: object|null }) => void} onChange
 * @param {{
 *   client?: object,
 *   channelName?: string,
 *   sessionId?: string,
 *   onStatus?: (status: "subscribed"|"error"|"unavailable", error?: unknown) => void,
 * }} [options]
 * @returns {() => void} unsubscribe
 */
export const subscribeToTableChatRealtime = (onChange, options = {}) => {
  const client = "client" in options ? options.client : supabase;
  const baseChannelName = options.channelName || TABLE_CHAT_REALTIME_CHANNEL;
  const onStatus = typeof options.onStatus === "function" ? options.onStatus : () => {};
  // Bila `sessionId` diberikan (halaman pelanggan), hanya perubahan untuk sesi
  // itu yang diteruskan -> lebih hemat & presisi.
  const sessionId = options.sessionId ? String(options.sessionId) : "";

  if (!client || typeof onChange !== "function") {
    onStatus("unavailable");
    return () => {};
  }

  let finalStatus = null;
  const report = (status, error) => {
    if (finalStatus) return;
    finalStatus = status;
    if (error === undefined) onStatus(status);
    else onStatus(status, error);
  };

  // Teruskan perubahan baris beserta nama tabelnya. `eventType`/`payload` tetap
  // disertakan agar konsumen bisa membaca isi baris baru secara langsung.
  const forward = (table) => (payload) => {
    onChange({
      table,
      eventType: payload?.eventType || payload?.event || "",
      payload: payload || null,
    });
  };

  const sessionFilter = { event: "*", schema: "public", table: "chat_sessions" };
  if (sessionId) sessionFilter.filter = `id=eq.${sessionId}`;
  const messageFilter = { event: "*", schema: "public", table: "chat_messages" };
  if (sessionId) messageFilter.filter = `sessionId=eq.${sessionId}`;

  const channelName = uniqueChannelTopic(baseChannelName);

  let channel;
  try {
    channel = client
      .channel(channelName)
      .on("postgres_changes", sessionFilter, forward("chat_sessions"))
      .on("postgres_changes", messageFilter, forward("chat_messages"))
      .subscribe((status, error) => {
        if (status === "SUBSCRIBED") report("subscribed");
        else if (status === "CHANNEL_ERROR" || status === "TIMED_OUT") report("error", error);
      });
  } catch {
    report("unavailable");
    return () => {};
  }

  let removed = false;
  return () => {
    if (removed) return;
    removed = true;
    try {
      client.removeChannel(channel);
    } catch {
      // Abaikan: channel mungkin sudah ditutup saat komponen unmount.
    }
  };
};
