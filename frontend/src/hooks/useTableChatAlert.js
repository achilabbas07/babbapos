import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import { chatAlerter } from "@/lib/chatSound";
import {
  nextFallbackPollMs,
  subscribeToTableChatRealtime,
} from "@/lib/realtimeTableChat";
import { countUnreadChats, detectNewCustomerChats, unreadBySession } from "@/lib/tableChatAlertState";

// Aturan notifikasi (baseline, balasan petugas, dsb.) ada di
// `@/lib/tableChatAlertState` agar bisa diuji langsung sebagai fungsi murni.
export { countUnreadChats, unreadBySession } from "@/lib/tableChatAlertState";

// Tab dianggap "aktif di depan mata" bila dokumen tidak dalam keadaan hidden.
const isDocumentVisible = () =>
  typeof document === "undefined" || document.visibilityState !== "hidden";

/**
 * Pantau chat meja untuk notifikasi bunyi + badge jumlah chat belum ditangani.
 *
 * Sumber data: `GET /api/table-chat/sessions?status=active`, disegarkan lewat
 * Supabase Realtime (tabel `chat_sessions`/`chat_messages`) dengan polling
 * cadangan. Saat tab chat aktif di depan mata, polling cadangan berjalan lebih
 * rapat (`TABLE_CHAT_ACTIVE_POLL_MS`) dan kembali santai
 * (`TABLE_CHAT_FALLBACK_POLL_MS`) begitu Realtime tersambung atau tab disembunyikan.
 * Fokus/`visibilitychange` juga memicu penyegaran seketika.
 *
 * Bunyi dibungkus throttle 2,5 detik oleh `chatSound.js` sehingga tidak berbunyi
 * bertubi-tubi saat beberapa meja memanggil bersamaan.
 *
 * @param {boolean} enabled set false untuk menonaktifkan (mis. sebelum login)
 * @param {{ onUnreadChange?: (count: number) => void, soundEnabled?: () => boolean }} [options]
 */
export const useTableChatAlert = (enabled = true, options = {}) => {
  const [unreadCount, setUnreadCount] = useState(0);
  const [activeCount, setActiveCount] = useState(0);
  const prevUnreadRef = useRef(null);
  const realtimeOkRef = useRef(false);
  const enabledRef = useRef(enabled);
  enabledRef.current = enabled;
  const onUnreadChangeRef = useRef(options.onUnreadChange);
  onUnreadChangeRef.current = options.onUnreadChange;
  const soundEnabledRef = useRef(options.soundEnabled);
  soundEnabledRef.current = options.soundEnabled;

  const refresh = useCallback(async () => {
    if (!enabledRef.current) return;
    try {
      const { data } = await api.get("/table-chat/sessions", { params: { status: "active" } });
      const sessions = Array.isArray(data) ? data : [];
      const total = countUnreadChats(sessions);
      const current = unreadBySession(sessions);

      setActiveCount(sessions.length);
      setUnreadCount(total);
      if (onUnreadChangeRef.current) onUnreadChangeRef.current(total);

      // Baseline pertama: tidak berbunyi (mencegah bunyi saat memuat riwayat lama).
      if (prevUnreadRef.current === null) {
        prevUnreadRef.current = current;
        return;
      }

      const fresh = detectNewCustomerChats(prevUnreadRef.current, current);
      prevUnreadRef.current = current;
      if (fresh.length === 0) return;
      const soundAllowed = soundEnabledRef.current ? soundEnabledRef.current() : true;
      if (soundAllowed) chatAlerter.play();
    } catch {
      // Best-effort: kegagalan jaringan tidak boleh mengganggu UI.
    }
  }, []);

  useEffect(() => {
    if (!enabled) {
      setUnreadCount(0);
      setActiveCount(0);
      prevUnreadRef.current = null;
      realtimeOkRef.current = false;
      return undefined;
    }

    refresh();
    const unsubscribe = subscribeToTableChatRealtime(refresh, {
      onStatus: (status) => {
        realtimeOkRef.current = status === "subscribed";
      },
    });

    // Interval cadangan adaptif: rapat saat tab aktif & Realtime belum tersambung,
    // santai saat Realtime sehat atau tab disembunyikan (hemat kuota).
    let pollId = null;
    const clearPoll = () => {
      if (pollId !== null) {
        clearInterval(pollId);
        pollId = null;
      }
    };
    const startPoll = () => {
      clearPoll();
      const ms = nextFallbackPollMs({
        realtimeHealthy: realtimeOkRef.current,
        visible: isDocumentVisible(),
      });
      pollId = setInterval(refresh, ms);
    };
    startPoll();

    // Kembali ke tab / fokus jendela -> segera segarkan & sesuaikan irama polling.
    const onResume = () => {
      refresh();
      startPoll();
    };
    document.addEventListener("visibilitychange", onResume);
    window.addEventListener("focus", onResume);

    return () => {
      unsubscribe();
      clearPoll();
      document.removeEventListener("visibilitychange", onResume);
      window.removeEventListener("focus", onResume);
    };
  }, [enabled, refresh]);

  return { unreadCount, activeCount, refresh };
};
