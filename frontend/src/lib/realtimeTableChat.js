import { supabase } from "../supabaseClient";

// Sinkronisasi real-time SESI chat meja via Supabase Realtime.
// Menu "Chat Meja" di sisi operasional langsung melihat sesi/percakapan baru
// tanpa refresh manual. Best-effort: bila Supabase belum dikonfigurasi atau
// tabel belum dipublikasikan ke Realtime, pemanggil jatuh ke polling berkala.
export const TABLE_CHAT_REALTIME_CHANNEL = "table-chat-realtime";

// Penghitung topik channel UNIK (lihat penjelasan di realtimeOpenBills.js):
// mencegah error "cannot add 'postgres_changes' callbacks ... after 'subscribe()'"
// pada React StrictMode / re-render / reconnect.
let channelTopicSequence = 0;
const uniqueChannelTopic = (base) => `${base}-${++channelTopicSequence}`;

/**
 * Berlangganan perubahan tabel `public.chat_sessions` dan `public.chat_messages`.
 *
 * @param {(payload?: object) => void} onChange
 * @param {{
 *   client?: object,
 *   channelName?: string,
 *   onStatus?: (status: "subscribed"|"error"|"unavailable", error?: unknown) => void,
 * }} [options]
 * @returns {() => void} unsubscribe
 */
export const subscribeToTableChatRealtime = (onChange, options = {}) => {
  const client = "client" in options ? options.client : supabase;
  const baseChannelName = options.channelName || TABLE_CHAT_REALTIME_CHANNEL;
  const onStatus = typeof options.onStatus === "function" ? options.onStatus : () => {};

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

  const channelName = uniqueChannelTopic(baseChannelName);

  let channel;
  try {
    channel = client
      .channel(channelName)
      .on("postgres_changes", { event: "*", schema: "public", table: "chat_sessions" }, () => onChange())
      .on("postgres_changes", { event: "*", schema: "public", table: "chat_messages" }, () => onChange())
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

// Interval polling cadangan (ms) bila Realtime tidak tersedia/bermasalah.
export const TABLE_CHAT_FALLBACK_POLL_MS = 15000;
