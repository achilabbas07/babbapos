import {
  MAX_MESSAGE_LENGTH,
  QUICK_HELP_PRESETS,
  SESSION_MINUTES,
  STAFF_QUICK_REPLIES,
  buildTableChatPath,
  buildTableChatUrl,
  clampMessage,
  formatCountdown,
  isSessionActive,
  mergeMessages,
  normalizeMessages,
  normalizeSession,
  parseTableChatToken,
  remainingSeconds,
  selectNewCustomerMessages,
  sessionStatusLabel,
  validateMessage,
} from "./tableChat";

describe("aturan sesi chat meja", () => {
  it("sesi berlaku tepat 5 menit", () => {
    expect(SESSION_MINUTES).toBe(5);
  });

  it("batas pesan 160 karakter & semua preset bantuan cepat muat", () => {
    expect(MAX_MESSAGE_LENGTH).toBe(160);
    for (const preset of QUICK_HELP_PRESETS) {
      expect(preset.length).toBeLessThanOrEqual(MAX_MESSAGE_LENGTH);
    }
  });

  it("menyediakan jawaban cepat petugas & semuanya muat 160 karakter", () => {
    expect(STAFF_QUICK_REPLIES).toEqual([
      "Ok, silakan tunggu ya...",
      "Baik, pelayan segera ke meja Anda.",
      "Orderan sedang disiapkan.",
      "Pesanan sebentar lagi diantar ke meja.",
      "Maaf, stok lagi kosong.",
      "Baik, permintaan Anda segera diantar.",
    ]);
    for (const preset of STAFF_QUICK_REPLIES) {
      expect(preset.length).toBeLessThanOrEqual(MAX_MESSAGE_LENGTH);
      expect(validateMessage(preset)).toBe("");
    }
  });
});

describe("tautan & QR halaman chat meja", () => {
  it("membangun path /t/<token>", () => {
    expect(buildTableChatPath("TOKEN-1")).toBe("/t/TOKEN-1");
    expect(buildTableChatPath("")).toBe("");
  });

  it("membangun URL penuh untuk isi QR dari token permanen", () => {
    expect(buildTableChatUrl("TOKEN-1", "https://pos.example.com/"))
      .toBe("https://pos.example.com/t/TOKEN-1");
  });

  it("membaca kembali token dari path", () => {
    expect(parseTableChatToken("/t/ABC.def")).toBe("ABC.def");
    expect(parseTableChatToken("/t/ABC/")).toBe("ABC");
    expect(parseTableChatToken("/pos")).toBe("");
    expect(parseTableChatToken("")).toBe("");
  });
});

describe("hitung mundur & status sesi", () => {
  const now = Date.parse("2026-01-01T00:00:00+00:00");

  it("menghitung sisa detik dari expires_at", () => {
    expect(remainingSeconds("2026-01-01T00:05:00+00:00", now)).toBe(300);
    expect(remainingSeconds("2025-12-31T23:59:00+00:00", now)).toBe(0);
    expect(remainingSeconds("bukan-tanggal", now)).toBe(0);
  });

  it("memformat sisa waktu M:SS", () => {
    expect(formatCountdown(300)).toBe("5:00");
    expect(formatCountdown(65)).toBe("1:05");
    expect(formatCountdown(-4)).toBe("0:00");
  });

  it("sesi hanya aktif bila status open & belum lewat", () => {
    expect(isSessionActive({ status: "open", expires_at: "2026-01-01T00:05:00+00:00" }, now)).toBe(true);
    expect(isSessionActive({ status: "open", expires_at: "2025-12-31T23:00:00+00:00" }, now)).toBe(false);
    expect(isSessionActive({ status: "closed", expires_at: "2026-01-01T00:05:00+00:00" }, now)).toBe(false);
    expect(isSessionActive(null, now)).toBe(false);
  });

  it("memberi label status yang ramah petugas", () => {
    expect(sessionStatusLabel({ status: "open", expires_at: "2026-01-01T00:05:00+00:00" }, now)).toBe("Aktif");
    expect(sessionStatusLabel({ status: "open", expires_at: "2025-12-31T23:00:00+00:00" }, now)).toBe("Kedaluwarsa");
    expect(sessionStatusLabel({ status: "closed" }, now)).toBe("Selesai");
    expect(sessionStatusLabel(null, now)).toBe("Tidak ada sesi");
  });
});

describe("normalisasi & penggabungan pesan", () => {
  it("menormalkan sesi dari respons API (id/_id)", () => {
    expect(normalizeSession({ _id: "S-1", status: "open", unread_count: "2" })).toMatchObject({
      id: "S-1",
      status: "open",
      unread_count: 2,
    });
    expect(normalizeSession(null)).toBeNull();
  });

  it("mengurutkan pesan berdasarkan id", () => {
    const rows = [
      { _id: "M-3", body: "c", sender: "staff" },
      { _id: "M-1", body: "a", sender: "customer" },
      { _id: "M-2", body: "b", sender: "customer" },
    ];
    expect(normalizeMessages(rows).map((m) => m.id)).toEqual(["M-1", "M-2", "M-3"]);
  });

  it("menggabungkan pesan tanpa duplikat", () => {
    const existing = [{ _id: "M-1", body: "a", sender: "customer" }];
    const incoming = [
      { _id: "M-1", body: "a", sender: "customer" },
      { _id: "M-2", body: "b", sender: "staff" },
    ];
    const merged = mergeMessages(existing, incoming);
    expect(merged.map((m) => m.id)).toEqual(["M-1", "M-2"]);
  });
});

describe("batas & validasi pesan", () => {
  it("memotong teks melebihi batas", () => {
    expect(clampMessage("x".repeat(200)).length).toBe(MAX_MESSAGE_LENGTH);
  });

  it("menolak pesan kosong / terlalu panjang", () => {
    expect(validateMessage("   ")).toBe("Pesan tidak boleh kosong.");
    expect(validateMessage("x".repeat(161))).toBe("Pesan maksimal 160 karakter.");
    expect(validateMessage("halo")).toBe("");
  });
});

describe("deteksi pesan pelanggan baru (notifikasi bunyi)", () => {
  const base = Date.parse("2026-01-01T00:00:00+00:00");

  it("hanya mengembalikan pesan pelanggan yang baru & belum dilihat", () => {
    const messages = [
      { _id: "M-1", sender: "customer", created_at: "2026-01-01T00:00:10+00:00" },
      { _id: "M-2", sender: "staff", created_at: "2026-01-01T00:00:11+00:00" },
      { _id: "M-3", sender: "customer", created_at: "2026-01-01T00:00:12+00:00" },
    ];
    const result = selectNewCustomerMessages(messages, {
      seenIds: new Set(["M-1"]),
      lastSeenAt: base,
      now: base + 60000,
    });
    expect(result.map((m) => m.id)).toEqual(["M-3"]);
  });

  it("mengabaikan pesan lama sebelum waktu tangani terakhir", () => {
    const messages = [{ _id: "M-9", sender: "customer", created_at: "2025-12-31T23:59:00+00:00" }];
    expect(selectNewCustomerMessages(messages, { lastSeenAt: base, now: base + 60000 })).toHaveLength(0);
  });
});
