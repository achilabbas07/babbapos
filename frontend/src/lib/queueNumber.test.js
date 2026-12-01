import {
  DEFAULT_QUEUE_RESET_PERIOD,
  normalizeQueueResetPeriod,
  nextLocalQueueNumber,
  queueResetPeriodKey,
  queueResetPeriodLabel,
  QUEUE_RESET_PERIOD_OPTIONS,
  __resetLocalQueueCounter,
} from "./queueNumber";

// Captures the setting persisted by the Profil Usaha page + ProfileContext and
// the wiring of POS.jsx, so the reset-period feature cannot silently drift.
import fs from "fs";
import path from "path";

describe("queueResetPeriodKey — kunci periode kalender WITA", () => {
  test("harian memakai tanggal WITA, bukan tanggal UTC", () => {
    // 2026-03-01 23:30 UTC = 2026-03-02 07:30 WITA (UTC+8).
    const instant = new Date("2026-03-01T23:30:00Z");
    expect(queueResetPeriodKey("daily", instant)).toBe("20260302");
  });

  test("harian berganti tepat di pergantian hari WITA", () => {
    expect(queueResetPeriodKey("daily", new Date("2026-03-01T15:59:59Z"))).toBe("20260301"); // 23:59 WITA
    expect(queueResetPeriodKey("daily", new Date("2026-03-01T16:00:00Z"))).toBe("20260302"); // 00:00 WITA
  });

  test("mingguan memakai pekan Senin–Minggu dan stabil sepanjang pekan", () => {
    const senin = queueResetPeriodKey("weekly", new Date("2026-01-05T03:00:00Z")); // Senin
    const minggu = queueResetPeriodKey("weekly", new Date("2026-01-11T03:00:00Z")); // Minggu
    const seninBerikut = queueResetPeriodKey("weekly", new Date("2026-01-12T03:00:00Z"));
    expect(senin).toBe(minggu);
    expect(seninBerikut).not.toBe(senin);
  });

  test("bulanan memakai tahun+bulan WITA", () => {
    expect(queueResetPeriodKey("monthly", new Date("2026-03-15T03:00:00Z"))).toBe("202603");
    expect(queueResetPeriodKey("monthly", new Date("2026-04-01T03:00:00Z"))).toBe("202604");
  });

  test("tahunan memakai tahun WITA", () => {
    expect(queueResetPeriodKey("yearly", new Date("2026-12-31T03:00:00Z"))).toBe("2026");
    expect(queueResetPeriodKey("yearly", new Date("2027-01-01T03:00:00Z"))).toBe("2027");
  });
});

describe("normalizeQueueResetPeriod", () => {
  test("menerima nilai sah (case-insensitive)", () => {
    expect(normalizeQueueResetPeriod("weekly")).toBe("weekly");
    expect(normalizeQueueResetPeriod("MONTHLY")).toBe("monthly");
  });

  test("nilai tak dikenal kembali ke Harian", () => {
    expect(normalizeQueueResetPeriod("")).toBe(DEFAULT_QUEUE_RESET_PERIOD);
    expect(normalizeQueueResetPeriod(null)).toBe(DEFAULT_QUEUE_RESET_PERIOD);
    expect(normalizeQueueResetPeriod("hourly")).toBe(DEFAULT_QUEUE_RESET_PERIOD);
  });

  test("label memakai opsi yang tersedia", () => {
    expect(queueResetPeriodLabel("daily")).toBe("Harian");
    expect(queueResetPeriodLabel("yearly")).toBe("Tahunan");
    expect(queueResetPeriodLabel("ngawur")).toBe("Harian");
  });
});

describe("nextLocalQueueNumber — fallback offline ikut periode", () => {
  beforeEach(() => {
    window.localStorage.clear();
    __resetLocalQueueCounter();
  });

  test("mulai dari 1 pada periode baru", () => {
    expect(nextLocalQueueNumber("daily", new Date("2026-03-01T03:00:00Z"))).toBe(1);
  });

  test("bertambah selama periode sama", () => {
    const day = new Date("2026-03-01T03:00:00Z");
    expect(nextLocalQueueNumber("daily", day)).toBe(1);
    expect(nextLocalQueueNumber("daily", day)).toBe(2);
    expect(nextLocalQueueNumber("daily", day)).toBe(3);
  });

  test("kembali ke 1 saat hari berganti (harian)", () => {
    expect(nextLocalQueueNumber("daily", new Date("2026-03-01T03:00:00Z"))).toBe(1);
    expect(nextLocalQueueNumber("daily", new Date("2026-03-01T04:00:00Z"))).toBe(2);
    expect(nextLocalQueueNumber("daily", new Date("2026-03-02T04:00:00Z"))).toBe(1);
  });

  test("bulanan tidak reset di tengah bulan, reset di bulan berikutnya", () => {
    expect(nextLocalQueueNumber("monthly", new Date("2026-03-05T03:00:00Z"))).toBe(1);
    expect(nextLocalQueueNumber("monthly", new Date("2026-03-28T03:00:00Z"))).toBe(2);
    expect(nextLocalQueueNumber("monthly", new Date("2026-04-02T03:00:00Z"))).toBe(1);
  });

  test("tahunan tidak reset sampai tahun berganti", () => {
    expect(nextLocalQueueNumber("yearly", new Date("2026-06-05T03:00:00Z"))).toBe(1);
    expect(nextLocalQueueNumber("yearly", new Date("2026-11-28T03:00:00Z"))).toBe(2);
    expect(nextLocalQueueNumber("yearly", new Date("2027-01-02T03:00:00Z"))).toBe(1);
  });
});

describe("pengaturan periode reset nomor urut", () => {
  const readSource = (...segments) =>
    fs.readFileSync(path.join(__dirname, "..", ...segments), "utf8");

  test("menyediakan 4 pilihan Harian/Mingguan/Bulanan/Tahunan", () => {
    expect(QUEUE_RESET_PERIOD_OPTIONS.map((o) => o.value)).toEqual([
      "daily",
      "weekly",
      "monthly",
      "yearly",
    ]);
    expect(QUEUE_RESET_PERIOD_OPTIONS.map((o) => o.label)).toEqual([
      "Harian",
      "Mingguan",
      "Bulanan",
      "Tahunan",
    ]);
  });

  test("halaman Profil Usaha menyimpan pilihan ke /app-profile", () => {
    const profile = readSource("pages", "Profile.jsx");
    expect(profile).toContain('profile-queueResetPeriod-select');
    expect(profile).toContain("queueResetPeriod");
    expect(profile).toContain('api.put("/app-profile"');
  });

  test("ProfileContext memuat queueResetPeriod dari /app-profile", () => {
    const context = readSource("context", "ProfileContext.jsx");
    expect(context).toMatch(/queueResetPeriod:\s*"daily"/);
    expect(context).toContain('api.get("/app-profile")');
  });

  test("POS memakai nomor urut otoritatif server + fallback per periode", () => {
    const pos = readSource("pages", "POS.jsx");
    expect(pos).toContain('api.post("/queue-number"');
    expect(pos).toContain("nextLocalQueueNumber(profile.queueResetPeriod)");
    // RPC lama tidak lagi jadi sumber nomor urut.
    expect(pos).not.toContain("increment_bill_seq");
  });
});
