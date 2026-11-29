// Halaman chat meja untuk PELANGGAN (dibuka dari QR di meja).
//
// Alamat: `/t/<token>` — token meja bersifat PERMANEN (tidak dirotasi), jadi QR
// yang ditempel di meja bisa dipakai terus-menerus.
//
// ATURAN:
//  - Halaman ini PUBLIK (di luar Layout/Protected) supaya pelanggan tidak perlu
//    login. Hanya chat singkat + bantuan cepat.
//  - Satu sesi berlaku TEPAT 5 menit sejak dibuka dan TIDAK diperpanjang tiap
//    pesan masuk. Setelah berakhir, pelanggan bisa memulai sesi baru.
//  - Pesan dibatasi maksimum 160 karakter.
//  - TIDAK menyentuh skema/aturan tabel `tables`, struk/printer, laporan tutup
//    shift, void, diskon pembelian, maupun jurnal keuangan.
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useParams } from "react-router-dom";
import { AlertTriangle, Loader2, MessageSquarePlus, Send, Timer } from "lucide-react";
import { toast } from "sonner";
import { api, errMsg } from "@/lib/api";
import { useProfile } from "@/context/ProfileContext";
import { Button } from "@/components/ui/button";
import {
  MAX_MESSAGE_LENGTH,
  QUICK_HELP_PRESETS,
  SESSION_MINUTES,
  clampMessage,
  formatCountdown,
  isSessionActive,
  mergeMessages,
  normalizeSession,
  remainingSeconds,
  validateMessage,
} from "@/lib/tableChat";
import {
  nextFallbackPollMs,
  subscribeToTableChatRealtime,
} from "@/lib/realtimeTableChat";

// Tab dianggap "aktif di depan mata" bila dokumen tidak dalam keadaan hidden.
const isDocumentVisible = () =>
  typeof document === "undefined" || document.visibilityState !== "hidden";

const Bubble = ({ message }) => {
  const mine = message.sender === "customer";
  return (
    <div className={`flex ${mine ? "justify-end" : "justify-start"}`} data-testid={`chat-bubble-${message.sender}`}>
      <div
        className={`max-w-[85%] whitespace-pre-wrap break-words rounded-2xl px-3.5 py-2.5 text-sm shadow-sm ${
          mine
            ? "rounded-br-sm bg-primary text-primary-foreground"
            : "rounded-bl-sm border border-border bg-card text-foreground"
        }`}
      >
        {!mine && (
          <p className="mb-0.5 text-[11px] font-semibold uppercase tracking-wider opacity-70">
            {message.senderName || "Petugas"}
          </p>
        )}
        {message.body}
      </div>
    </div>
  );
};

export default function TableChatPublic() {
  const { token = "" } = useParams();
  const { appName } = useProfile();

  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [table, setTable] = useState(null);
  const [session, setSession] = useState(null);
  const [messages, setMessages] = useState([]);
  const [draft, setDraft] = useState("");
  const [sending, setSending] = useState(false);
  const [opening, setOpening] = useState(false);
  const [now, setNow] = useState(() => Date.now());

  const bottomRef = useRef(null);
  const sessionRef = useRef(null);
  sessionRef.current = session;
  // Status Realtime dibaca di dalam interval tanpa memicu pembuatan ulang
  // langganan (cukup lewat ref).
  const realtimeOkRef = useRef(false);

  // --- Pemuatan awal: info meja + sesi aktif ---------------------------------
  useEffect(() => {
    let active = true;
    setLoading(true);
    setError("");
    api.get("/table-chat/session", { params: { token } })
      .then(({ data }) => {
        if (!active) return;
        setTable(data.table || null);
        setSession(normalizeSession(data.session));
      })
      .catch((e) => {
        if (!active) return;
        setError(errMsg(e));
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => { active = false; };
  }, [token]);

  // --- Hitung mundur (1 detik) ----------------------------------------------
  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(id);
  }, []);

  const active = isSessionActive(session, now);
  const secondsLeft = session ? remainingSeconds(session.expires_at, now) : 0;

  // --- Muat pesan sesi -------------------------------------------------------
  const loadMessages = useCallback(async () => {
    const current = sessionRef.current;
    if (!current?.id) return;
    try {
      const { data } = await api.get("/table-chat/messages", {
        params: { token, sessionId: current.id },
      });
      setMessages((prev) => mergeMessages(prev, data.messages || []));
      const next = normalizeSession(data.session);
      if (next) setSession(next);
    } catch (e) {
      // Sesi yang sudah berakhir (409) bukan gangguan: tampilkan tombol sesi baru.
      if (e?.response?.status !== 409 && e?.response?.status !== 404) {
        console.warn("Gagal memuat pesan chat meja", e);
      }
      if (e?.response?.status === 409) {
        setSession((prev) => (prev ? { ...prev, status: "closed" } : prev));
      }
    }
  }, [token]);

  // Balasan petugas tampil seketika lewat Supabase Realtime (difilter ke sesi
  // ini saja). Bila Realtime tidak tersedia, polling cadangan tetap berjalan.
  useEffect(() => {
    if (!session?.id) return undefined;
    const sessionId = session.id;
    loadMessages();
    if (!active) return undefined;

    let pollId = null;
    const schedulePoll = () => {
      if (pollId !== null) clearInterval(pollId);
      const ms = nextFallbackPollMs({
        realtimeHealthy: realtimeOkRef.current,
        visible: isDocumentVisible(),
      });
      pollId = setInterval(loadMessages, ms);
    };

    const unsubscribe = subscribeToTableChatRealtime(() => { loadMessages(); }, {
      sessionId,
      onStatus: (status) => {
        realtimeOkRef.current = status === "subscribed";
        schedulePoll();
      },
    });
    schedulePoll();

    // Kembali ke tab / fokus jendela -> segera segarkan & sesuaikan irama polling.
    const onResume = () => {
      loadMessages();
      schedulePoll();
    };
    document.addEventListener("visibilitychange", onResume);
    window.addEventListener("focus", onResume);

    return () => {
      unsubscribe();
      if (pollId !== null) clearInterval(pollId);
      document.removeEventListener("visibilitychange", onResume);
      window.removeEventListener("focus", onResume);
    };
  }, [session?.id, active, loadMessages]);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ block: "end" });
  }, [messages.length]);

  // --- Aksi: buka sesi baru (5 menit) ---------------------------------------
  const openSession = useCallback(async () => {
    setOpening(true);
    try {
      const { data } = await api.post("/table-chat/sessions", { token });
      setSession(normalizeSession(data));
      setMessages([]);
      setDraft("");
      toast.success(`Sesi chat dibuka — berlaku ${SESSION_MINUTES} menit.`);
    } catch (e) {
      toast.error(errMsg(e));
    } finally {
      setOpening(false);
    }
  }, [token]);

  // --- Aksi: kirim pesan ----------------------------------------------------
  const send = useCallback(async (text) => {
    const current = sessionRef.current;
    const invalid = validateMessage(text);
    if (invalid) {
      toast.error(invalid);
      return;
    }
    if (!current?.id) {
      toast.error("Sesi chat belum dibuka.");
      return;
    }
    setSending(true);
    try {
      const { data } = await api.post("/table-chat/messages", {
        token,
        sessionId: current.id,
        body: String(text).trim(),
      });
      setMessages((prev) => mergeMessages(prev, [data]));
      setDraft("");
    } catch (e) {
      const status = e?.response?.status;
      if (status === 409) {
        setSession((prev) => (prev ? { ...prev, status: "closed" } : prev));
      }
      toast.error(errMsg(e));
    } finally {
      setSending(false);
    }
  }, [token]);

  const onSubmit = (event) => {
    event.preventDefault();
    send(draft);
  };

  const presets = useMemo(() => QUICK_HELP_PRESETS, []);
  const showStart = !session || !active;

  return (
    <div className="min-h-dvh bg-secondary/40">
      <div className="mx-auto flex min-h-dvh w-full max-w-xl flex-col bg-background shadow-sm sm:my-4 sm:min-h-[calc(100dvh-2rem)] sm:rounded-3xl sm:border sm:border-border">
        {/* Header */}
        <header className="flex items-center gap-3 rounded-t-3xl border-b border-border bg-card px-4 py-3.5">
          <div className="grid h-10 w-10 shrink-0 place-items-center rounded-xl bg-primary/15 text-primary">
            <MessageSquarePlus className="h-5 w-5" />
          </div>
          <div className="min-w-0 flex-1">
            <p className="truncate text-[11px] uppercase tracking-[0.18em] text-muted-foreground">{appName}</p>
            <p data-testid="table-chat-table-name" className="truncate text-base font-bold leading-tight">
              {table?.name || (loading ? "Memuat meja..." : "Meja")}
            </p>
            {table?.area && <p className="truncate text-xs text-muted-foreground">{table.area}</p>}
          </div>
          {session?.id && (
            <div
              data-testid="table-chat-countdown"
              className={`flex shrink-0 items-center gap-1.5 rounded-xl px-2.5 py-1.5 font-mono text-sm font-bold tabular-nums ${
                active ? "bg-emerald-100 text-emerald-700" : "bg-muted text-muted-foreground"
              }`}
            >
              <Timer className="h-3.5 w-3.5" />
              {active ? formatCountdown(secondsLeft) : "Selesai"}
            </div>
          )}
        </header>

        {/* Isi */}
        <div className="flex-1 overflow-y-auto px-4 py-4">
          {loading && (
            <p className="flex items-center justify-center gap-2 py-16 text-sm text-muted-foreground">
              <Loader2 className="h-4 w-4 animate-spin" /> Memuat...
            </p>
          )}

          {!loading && error && (
            <div data-testid="table-chat-error" className="mx-auto max-w-sm rounded-2xl border border-destructive/40 bg-destructive/5 px-4 py-5 text-center text-sm text-destructive">
              <AlertTriangle className="mx-auto mb-2 h-5 w-5" />
              {error}
            </div>
          )}

          {!loading && !error && (
            <>
              {showStart && (
                <div className="mx-auto max-w-sm space-y-4 py-6 text-center">
                  <div className="mx-auto grid h-14 w-14 place-items-center rounded-2xl bg-primary/10 text-primary">
                    <MessageSquarePlus className="h-7 w-7" />
                  </div>
                  <div>
                    <h1 className="text-lg font-bold">
                      {session ? "Sesi chat berakhir" : "Butuh bantuan cepat?"}
                    </h1>
                    <p className="mt-1 text-sm text-muted-foreground">
                      Kirim pesan singkat ke petugas. Sesi berlaku {SESSION_MINUTES} menit,
                      setelah itu Anda bisa memulai sesi baru.
                    </p>
                  </div>
                  <Button
                    data-testid="table-chat-open-session"
                    className="h-12 w-full"
                    disabled={opening}
                    onClick={openSession}
                  >
                    {opening ? <Loader2 className="h-4 w-4 animate-spin" /> : <MessageSquarePlus className="h-4 w-4" />}
                    {opening ? "Membuka..." : "Mulai Sesi Baru"}
                  </Button>
                </div>
              )}

              {!showStart && (
                <div className="space-y-3" data-testid="table-chat-messages">
                  {messages.length === 0 && (
                    <p className="py-8 text-center text-sm text-muted-foreground">
                      Belum ada pesan. Ketuk salah satu bantuan cepat di bawah atau tulis pesan Anda.
                    </p>
                  )}
                  {messages.map((m) => <Bubble key={m.id} message={m} />)}
                  <div ref={bottomRef} />
                </div>
              )}
            </>
          )}
        </div>

        {/* Input / bantuan cepat */}
        {!loading && !error && (
          <div className="border-t border-border bg-card px-4 pb-safe pt-3 sm:rounded-b-3xl">
            {!showStart && (
              <div className="mb-2 flex gap-2 overflow-x-auto pb-1" data-testid="table-chat-presets">
                {presets.map((p) => (
                  <button
                    key={p}
                    type="button"
                    data-testid="table-chat-preset"
                    disabled={sending}
                    onClick={() => send(p)}
                    className="shrink-0 rounded-full border border-border bg-background px-3 py-1.5 text-xs font-medium text-foreground transition-colors hover:border-primary hover:text-primary disabled:opacity-50"
                  >
                    {p}
                  </button>
                ))}
              </div>
            )}
            <form onSubmit={onSubmit} className="flex items-end gap-2">
              <div className="min-w-0 flex-1">
                <textarea
                  data-testid="table-chat-input"
                  rows={1}
                  value={draft}
                  disabled={showStart || sending}
                  onChange={(e) => setDraft(clampMessage(e.target.value))}
                  placeholder={showStart ? "Mulai sesi untuk mengirim pesan" : "Tulis pesan singkat (maks 160 karakter)"}
                  className="max-h-24 min-h-11 w-full resize-none rounded-xl border border-border bg-background px-3 py-2.5 text-sm outline-none focus:border-primary disabled:opacity-60"
                />
                <p className="mt-1 text-right text-[11px] tabular-nums text-muted-foreground">
                  {draft.length}/{MAX_MESSAGE_LENGTH}
                </p>
              </div>
              <Button
                type="submit"
                data-testid="table-chat-send"
                disabled={showStart || sending || !draft.trim()}
                className="h-11 shrink-0 px-4"
              >
                {sending ? <Loader2 className="h-4 w-4 animate-spin" /> : <Send className="h-4 w-4" />}
                Kirim
              </Button>
            </form>
          </div>
        )}
      </div>
    </div>
  );
}
