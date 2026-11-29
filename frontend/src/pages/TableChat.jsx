// Menu khusus "Chat Meja" (sisi operasional: admin / kasir / waiter).
//
// Fungsi:
//  - Daftar sesi chat aktif per meja (dengan jumlah pesan belum ditangani).
//  - Balas chat singkat (maksimum 160 karakter) & tutup sesi yang sudah selesai.
//  - Tombol Suara Aktif / Nonaktif untuk notifikasi bunyi chat baru.
//  - Tab QR Meja: tampilkan / unduh / cetak QR permanen untuk tiap meja.
//
// ATURAN YANG DIPATUHI: TIDAK mengubah skema/aturan tabel `tables`, alur meja,
// struk/printer, laporan tutup shift, void, diskon pembelian, maupun jurnal.
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Bell,
  BellOff,
  Loader2,
  MessageSquare,
  QrCode,
  RefreshCw,
  Send,
  Volume2,
  VolumeX,
  XCircle,
} from "lucide-react";
import { toast } from "sonner";
import { api, errMsg, fmtTime } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { PageHeader, Empty } from "@/components/PageHeader";
import { Switch } from "@/components/ui/switch";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import {
  MAX_MESSAGE_LENGTH,
  STAFF_QUICK_REPLIES,
  clampMessage,
  formatCountdown,
  isSessionActive,
  mergeMessages,
  normalizeSession,
  remainingSeconds,
  sessionStatusLabel,
  validateMessage,
} from "@/lib/tableChat";
import { chatAlerter, readChatSoundEnabled, writeChatSoundEnabled } from "@/lib/chatSound";
import {
  TABLE_CHAT_ACTIVE_POLL_MS,
  nextFallbackPollMs,
  subscribeToTableChatRealtime,
} from "@/lib/realtimeTableChat";
import { TableQrDialog } from "@/components/chat/TableQrDialog";

// Tab dianggap "aktif di depan mata" bila dokumen tidak dalam keadaan hidden.
const isDocumentVisible = () =>
  typeof document === "undefined" || document.visibilityState !== "hidden";

const SessionRow = ({ session, active, selected, onSelect, now }) => (
  <button
    type="button"
    data-testid={`chat-session-${session.id}`}
    onClick={() => onSelect(session)}
    className={`flex w-full items-start gap-3 rounded-2xl border px-3.5 py-3 text-left transition-colors ${
      selected
        ? "border-primary bg-primary/5"
        : "border-border bg-card hover:border-primary/50"
    }`}
  >
    <div className="grid h-10 w-10 shrink-0 place-items-center rounded-xl bg-secondary text-sm font-bold">
      {(session.tableName || "?").slice(0, 2).toUpperCase()}
    </div>
    <div className="min-w-0 flex-1">
      <div className="flex items-center gap-2">
        <p className="truncate text-sm font-semibold">{session.tableName || session.tableId}</p>
        {Number(session.unread_count) > 0 && (
          <span
            data-testid={`chat-unread-${session.id}`}
            className="ml-auto inline-flex h-5 min-w-[1.25rem] shrink-0 items-center justify-center rounded-full bg-red-600 px-1.5 text-[11px] font-bold text-white"
          >
            {Number(session.unread_count) > 99 ? "99+" : session.unread_count}
          </span>
        )}
      </div>
      <p className="mt-0.5 line-clamp-1 text-xs text-muted-foreground">
        {session.last_message || "Belum ada pesan"}
      </p>
      <div className="mt-1 flex items-center gap-2 text-[11px] text-muted-foreground">
        <span className={active ? "font-medium text-emerald-600" : "font-medium text-amber-600"}>
          {sessionStatusLabel(session, now)}
        </span>
        {active && <span className="font-mono tabular-nums">{formatCountdown(remainingSeconds(session.expires_at, now))}</span>}
        <span className="ml-auto">{session.last_message_at ? fmtTime(session.last_message_at) : "-"}</span>
      </div>
    </div>
  </button>
);

const ChatPanel = ({ session, onChanged }) => {
  const [messages, setMessages] = useState([]);
  const [draft, setDraft] = useState("");
  const [loading, setLoading] = useState(true);
  const [sending, setSending] = useState(false);
  const [closing, setClosing] = useState(false);
  const [now, setNow] = useState(() => Date.now());
  const bottomRef = useRef(null);
  const sessionId = session?.id || "";
  const active = isSessionActive(session, now);

  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(id);
  }, []);

  const load = useCallback(async () => {
    if (!sessionId) return;
    try {
      const { data } = await api.get(`/table-chat/sessions/${sessionId}/messages`);
      setMessages((prev) => mergeMessages(prev, data.messages || []));
    } catch (e) {
      toast.error(errMsg(e));
    } finally {
      setLoading(false);
    }
  }, [sessionId]);

  useEffect(() => {
    setMessages([]);
    setDraft("");
    setLoading(true);
    load();
  }, [load]);

  // Induk halaman menyegarkan daftar sesi lewat Realtime; saat tanda waktu pesan
  // terakhir berubah, muat ulang percakapan supaya balasan pelanggan langsung
  // tampil tanpa menunggu polling cadangan.
  useEffect(() => {
    if (!session?.last_message_at) return;
    load();
  }, [session?.last_message_at, load]);

  // Polling hanya saat sesi masih berlaku; realtime di halaman induk juga
  // memicu `load()` lewat perubahan `session` (lihat pemakaian di bawah).
  // Interval aktif dipakai supaya balasan pelanggan tetap tampil rapat walau
  // Realtime sedang tidak tersedia.
  useEffect(() => {
    if (!sessionId || !active) return undefined;
    const id = setInterval(load, TABLE_CHAT_ACTIVE_POLL_MS);
    return () => clearInterval(id);
  }, [sessionId, active, load]);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ block: "end" });
  }, [messages.length]);

  const send = useCallback(async (presetText) => {
    // `presetText` dipakai oleh tombol jawaban cepat (kirim sekali klik);
    // tanpa argumen, kirim isi kolom balas.
    const body = typeof presetText === "string" ? presetText : draft;
    const invalid = validateMessage(body);
    if (invalid) {
      toast.error(invalid);
      return;
    }
    setSending(true);
    try {
      const { data } = await api.post(`/table-chat/sessions/${sessionId}/messages`, {
        body: String(body).trim(),
      });
      setMessages((prev) => mergeMessages(prev, [data]));
      setDraft("");
      // Petugas membalas -> notifikasi untuk sesi ini dimatikan.
      onChanged?.();
    } catch (e) {
      toast.error(errMsg(e));
    } finally {
      setSending(false);
    }
  }, [draft, sessionId, onChanged]);

  const closeSession = useCallback(async () => {
    setClosing(true);
    try {
      await api.post(`/table-chat/sessions/${sessionId}/close`);
      toast.success("Sesi chat ditutup.");
      onChanged?.();
    } catch (e) {
      toast.error(errMsg(e));
    } finally {
      setClosing(false);
    }
  }, [sessionId, onChanged]);

  return (
    <div className="flex h-full min-h-0 flex-col rounded-2xl border border-border bg-card">
      <div className="flex flex-wrap items-center gap-2 border-b border-border px-4 py-3">
        <div className="min-w-0 flex-1">
          <p className="truncate text-sm font-bold">{session.tableName || session.tableId}</p>
          <p className="text-[11px] text-muted-foreground">
            Dibuka {fmtTime(session.opened_at)} · {sessionStatusLabel(session, now)}
            {active && ` · sisa ${formatCountdown(remainingSeconds(session.expires_at, now))}`}
          </p>
        </div>
        <Button
          variant="outline"
          size="sm"
          data-testid="chat-close-session"
          disabled={closing || session.status !== "open"}
          onClick={closeSession}
        >
          <XCircle className="h-4 w-4" />Tutup Sesi
        </Button>
      </div>

      <div className="min-h-0 flex-1 space-y-2.5 overflow-y-auto px-4 py-3" data-testid="chat-thread">
        {loading && (
          <p className="flex items-center justify-center gap-2 py-10 text-sm text-muted-foreground">
            <Loader2 className="h-4 w-4 animate-spin" />Memuat percakapan...
          </p>
        )}
        {!loading && messages.length === 0 && (
          <p className="py-10 text-center text-sm text-muted-foreground">Belum ada pesan.</p>
        )}
        {messages.map((m) => {
          const mine = m.sender === "staff";
          return (
            <div key={m.id} className={`flex ${mine ? "justify-end" : "justify-start"}`}>
              <div
                data-testid={`chat-thread-bubble-${m.sender}`}
                className={`max-w-[80%] whitespace-pre-wrap break-words rounded-2xl px-3.5 py-2 text-sm shadow-sm ${
                  mine
                    ? "rounded-br-sm bg-primary text-primary-foreground"
                    : "rounded-bl-sm border border-border bg-secondary text-foreground"
                }`}
              >
                <p className="mb-0.5 text-[10px] font-semibold uppercase tracking-wider opacity-70">
                  {m.senderName || (mine ? "Petugas" : "Pelanggan")} · {fmtTime(m.created_at)}
                </p>
                {m.body}
              </div>
            </div>
          );
        })}
        <div ref={bottomRef} />
      </div>

      <div className="border-t border-border px-4 py-3">
        <div className="mb-2 flex flex-wrap gap-1.5" data-testid="chat-quick-replies">
          {STAFF_QUICK_REPLIES.map((text) => (
            <button
              key={text}
              type="button"
              data-testid="chat-quick-reply"
              disabled={!active || sending}
              onClick={() => send(text)}
              title={text}
              className="rounded-full border border-border bg-background px-2.5 py-1 text-[11px] font-medium text-muted-foreground transition-colors hover:border-primary hover:text-primary disabled:opacity-50"
            >
              {text}
            </button>
          ))}
        </div>
        <form
          onSubmit={(e) => { e.preventDefault(); send(); }}
          className="flex items-end gap-2"
        >
          <div className="min-w-0 flex-1">
            <textarea
              data-testid="chat-reply-input"
              rows={1}
              value={draft}
              disabled={!active || sending}
              onChange={(e) => setDraft(clampMessage(e.target.value))}
              placeholder={active ? "Balas singkat (maks 160 karakter)" : "Sesi sudah berakhir"}
              className="max-h-24 min-h-11 w-full resize-none rounded-xl border border-border bg-background px-3 py-2.5 text-sm outline-none focus:border-primary disabled:opacity-60"
            />
            <p className="mt-1 text-right text-[11px] tabular-nums text-muted-foreground">
              {draft.length}/{MAX_MESSAGE_LENGTH}
            </p>
          </div>
          <Button
            type="submit"
            data-testid="chat-reply-send"
            disabled={!active || sending || !draft.trim()}
            className="h-11 shrink-0 px-4"
          >
            {sending ? <Loader2 className="h-4 w-4 animate-spin" /> : <Send className="h-4 w-4" />}
            Kirim
          </Button>
        </form>
      </div>
    </div>
  );
};

export default function TableChat() {
  const [tab, setTab] = useState("chats");
  const [sessions, setSessions] = useState([]);
  const [loading, setLoading] = useState(true);
  const [selectedId, setSelectedId] = useState("");
  const [now, setNow] = useState(() => Date.now());
  const [soundOn, setSoundOn] = useState(() => readChatSoundEnabled());
  const [tables, setTables] = useState([]);
  const [qrTable, setQrTable] = useState(null);
  // Status Realtime dibaca di dalam interval tanpa memicu pembuatan ulang
  // langganan (cukup lewat ref).
  const realtimeOkRef = useRef(false);

  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(id);
  }, []);

  const loadSessions = useCallback(async () => {
    try {
      const { data } = await api.get("/table-chat/sessions", { params: { status: "active" } });
      const list = (Array.isArray(data) ? data : []).map(normalizeSession).filter(Boolean);
      setSessions(list);
      setSelectedId((prev) => (prev && list.some((s) => s.id === prev) ? prev : (list[0]?.id || "")));
      return list;
    } catch (e) {
      toast.error(errMsg(e));
      return [];
    } finally {
      setLoading(false);
    }
  }, []);

  const loadTables = useCallback(async () => {
    try {
      const { data } = await api.get("/table-chat/tables");
      setTables(Array.isArray(data) ? data : []);
    } catch {
      // Best-effort: tab QR tetap bisa dibuka nanti.
    }
  }, []);

  useEffect(() => {
    let alive = true;
    // Segarkan daftar sesi. Perubahan `last_message_at` pada sesi terpilih
    // otomatis memicu pemuatan ulang percakapan lewat <ChatPanel />.
    const refresh = async () => {
      await loadSessions();
    };

    let pollId = null;
    const schedulePoll = () => {
      if (!alive) return;
      if (pollId !== null) clearInterval(pollId);
      const ms = nextFallbackPollMs({
        realtimeHealthy: realtimeOkRef.current,
        visible: isDocumentVisible(),
      });
      pollId = setInterval(refresh, ms);
    };

    refresh();
    loadTables();

    // Realtime sebagai sumber utama. Saat channel tersambung, polling cadangan
    // diperlonggar; saat bermasalah, polling dirapatkan (khusus tab aktif).
    const unsubscribe = subscribeToTableChatRealtime(refresh, {
      onStatus: (status) => {
        realtimeOkRef.current = status === "subscribed";
        schedulePoll();
      },
    });

    schedulePoll();

    // Kembali ke tab / fokus jendela -> segera segarkan & sesuaikan irama polling.
    const onResume = () => {
      refresh();
      schedulePoll();
    };
    document.addEventListener("visibilitychange", onResume);
    window.addEventListener("focus", onResume);

    return () => {
      alive = false;
      unsubscribe();
      if (pollId !== null) clearInterval(pollId);
      document.removeEventListener("visibilitychange", onResume);
      window.removeEventListener("focus", onResume);
    };
  }, [loadSessions, loadTables]);

  // Buka kunci audio pada gestur pertama (mengatasi autoplay terblokir di
  // browser/WebView Android) supaya notifikasi chat berikutnya bisa berbunyi.
  useEffect(() => {
    const unlock = () => { chatAlerter.prime(); };
    window.addEventListener("pointerdown", unlock, { once: true });
    window.addEventListener("keydown", unlock, { once: true });
    return () => {
      window.removeEventListener("pointerdown", unlock);
      window.removeEventListener("keydown", unlock);
    };
  }, []);

  const toggleSound = (next) => {
    setSoundOn(next);
    writeChatSoundEnabled(next);
    if (next) {
      chatAlerter.prime();
      chatAlerter.resetThrottle();
      chatAlerter.play();
    }
  };

  const selected = useMemo(
    () => sessions.find((s) => s.id === selectedId) || null,
    [sessions, selectedId],
  );

  const unreadTotal = useMemo(
    () => sessions.reduce((sum, s) => sum + (Number(s.unread_count) || 0), 0),
    [sessions],
  );

  const openChat = useCallback(async (session) => {
    setSelectedId(session.id);
    if (Number(session.unread_count) > 0) {
      try {
        await api.post(`/table-chat/sessions/${session.id}/read`);
        setSessions((prev) => prev.map((s) => (s.id === session.id ? { ...s, unread_count: 0 } : s)));
      } catch {
        // Best-effort.
      }
    }
  }, []);

  return (
    <div>
      <PageHeader
        title="Chat Meja"
        subtitle="Bantuan cepat & chat singkat dua arah dari pelanggan (sesi 5 menit, maks 160 karakter)."
      >
        <Button variant="outline" onClick={() => { loadSessions(); loadTables(); }}>
          <RefreshCw className="h-4 w-4" />Segarkan
        </Button>
      </PageHeader>

      <Tabs value={tab} onValueChange={setTab}>
        <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
          <TabsList>
            <TabsTrigger value="chats" data-testid="tab-chats">
              <MessageSquare className="mr-1.5 h-4 w-4" />Percakapan
              {unreadTotal > 0 && (
                <span className="ml-2 inline-flex h-5 min-w-[1.25rem] items-center justify-center rounded-full bg-red-600 px-1.5 text-[11px] font-bold text-white">
                  {unreadTotal > 99 ? "99+" : unreadTotal}
                </span>
              )}
            </TabsTrigger>
            <TabsTrigger value="qr" data-testid="tab-qr">
              <QrCode className="mr-1.5 h-4 w-4" />QR Meja
            </TabsTrigger>
          </TabsList>

          <div className="flex items-center gap-2 rounded-xl border border-border bg-card px-3 py-2">
            {soundOn ? <Volume2 className="h-4 w-4 text-primary" /> : <VolumeX className="h-4 w-4 text-muted-foreground" />}
            <span className="text-xs font-medium">Suara {soundOn ? "Aktif" : "Nonaktif"}</span>
            <Switch
              data-testid="chat-sound-toggle"
              checked={soundOn}
              onCheckedChange={toggleSound}
              aria-label="Aktifkan notifikasi bunyi chat"
            />
          </div>
        </div>

        <TabsContent value="chats">
          {loading ? (
            <p className="flex items-center justify-center gap-2 py-16 text-sm text-muted-foreground">
              <Loader2 className="h-4 w-4 animate-spin" />Memuat chat...
            </p>
          ) : sessions.length === 0 ? (
            <Empty testid="chat-empty" text="Belum ada chat meja aktif. Pelanggan dapat memindai QR di meja untuk meminta bantuan." />
          ) : (
            <div className="grid gap-4 lg:grid-cols-[minmax(0,22rem)_minmax(0,1fr)]">
              <div className="space-y-2" data-testid="chat-session-list">
                {sessions.map((s) => (
                  <SessionRow
                    key={s.id}
                    session={s}
                    active={isSessionActive(s, now)}
                    selected={s.id === selectedId}
                    onSelect={openChat}
                    now={now}
                  />
                ))}
              </div>
              <div className="min-h-[26rem] lg:h-[calc(100dvh-16rem)]">
                {selected ? (
                  <ChatPanel key={selected.id} session={selected} onChanged={loadSessions} />
                ) : (
                  <Empty testid="chat-no-selection" text="Pilih salah satu percakapan di sebelah kiri." />
                )}
              </div>
            </div>
          )}
        </TabsContent>

        <TabsContent value="qr">
          {tables.length === 0 ? (
            <Empty testid="chat-qr-empty" text="Daftar meja belum tersedia. Muat ulang halaman ini." />
          ) : (
            <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
              {tables.map((t) => (
                <div
                  key={t.id}
                  data-testid={`chat-qr-table-${t.id}`}
                  className="flex items-center gap-3 rounded-2xl border border-border bg-card p-3.5"
                >
                  <div className="grid h-11 w-11 shrink-0 place-items-center rounded-xl bg-primary/10 text-primary">
                    <QrCode className="h-5 w-5" />
                  </div>
                  <div className="min-w-0 flex-1">
                    <p className="truncate text-sm font-semibold">{t.name}</p>
                    <p className="truncate text-xs text-muted-foreground">{t.area || "Tanpa area"}</p>
                  </div>
                  <Button
                    variant="outline"
                    size="sm"
                    data-testid={`chat-qr-open-${t.id}`}
                    onClick={() => setQrTable(t)}
                  >
                    Lihat QR
                  </Button>
                </div>
              ))}
            </div>
          )}
        </TabsContent>
      </Tabs>

      <div className="mt-6 flex items-start gap-2 rounded-2xl border border-border bg-card px-4 py-3 text-xs text-muted-foreground">
        {soundOn ? <Bell className="mt-0.5 h-4 w-4 shrink-0 text-primary" /> : <BellOff className="mt-0.5 h-4 w-4 shrink-0" />}
        <p>
          Bunyi singkat berbunyi setiap ada pesan pelanggan <strong>baru</strong> yang belum ditangani
          (bukan saat memuat riwayat lama atau saat Anda mengirim balasan), dengan jeda minimal 2,5 detik.
          Sesi otomatis berakhir setelah 5 menit.
        </p>
      </div>

      <TableQrDialog table={qrTable} onClose={() => setQrTable(null)} />
    </div>
  );
}
