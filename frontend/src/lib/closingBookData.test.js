// Uji helper murni + penjaga sumber (source-guard) untuk halaman Tutup Buku.
// Proyek ini TIDAK memakai React Testing Library, sehingga perilaku komponen
// diverifikasi lewat pembacaan sumber (fs) dan helper murni diuji langsung.
// Import RELATIF (jest/CRA di sini tidak me-resolve alias `@/`).

import fs from "fs";
import path from "path";
import {
  buildPeriodMonth,
  canAttemptClose,
  confirmSummary,
  describeReadiness,
  formatPeriodLabel,
  isValidPeriodMonth,
  normalizePeriods,
  normalizeReadiness,
  normalizeSnapshots,
  periodStatusLabel,
  snapshotTotals,
  validateCloseNotes,
} from "./closingBookData";

describe("isValidPeriodMonth / buildPeriodMonth", () => {
  test("menerima YYYY-MM bulan 01..12", () => {
    expect(isValidPeriodMonth("2026-11")).toBe(true);
    expect(isValidPeriodMonth("2026-01")).toBe(true);
  });
  test("menolak bulan di luar 01..12 & format lain", () => {
    expect(isValidPeriodMonth("2026-13")).toBe(false);
    expect(isValidPeriodMonth("2026-00")).toBe(false);
    expect(isValidPeriodMonth("2026-1")).toBe(false);
    expect(isValidPeriodMonth("November 2026")).toBe(false);
  });
  test("buildPeriodMonth mempadding bulan dan menolak nilai invalid", () => {
    expect(buildPeriodMonth(2026, "9")).toBe("2026-09");
    expect(buildPeriodMonth("2026", 11)).toBe("2026-11");
    expect(buildPeriodMonth(2026, 13)).toBeNull();
  });
});

describe("formatPeriodLabel", () => {
  test("menerjemahkan periode ke nama bulan Indonesia", () => {
    expect(formatPeriodLabel("2026-10")).toBe("Oktober 2026");
    expect(formatPeriodLabel("2026-01")).toBe("Januari 2026");
    expect(formatPeriodLabel("2026-12")).toBe("Desember 2026");
  });
  test("mengembalikan nilai asli bila format salah", () => {
    expect(formatPeriodLabel("x")).toBe("x");
    expect(formatPeriodLabel("")).toBe("—");
  });
});

describe("periodStatusLabel", () => {
  test("closed -> Tertutup, lainnya -> Terbuka", () => {
    expect(periodStatusLabel("closed")).toBe("Tertutup");
    expect(periodStatusLabel("open")).toBe("Terbuka");
    expect(periodStatusLabel(null)).toBe("Terbuka");
  });
});

describe("normalizePeriods", () => {
  test("memetakan snake_case + mengurutkan menurun", () => {
    const list = normalizePeriods({
      periods: [
        { period_month: "2026-09", status: "open", snapshot_account_count: 0 },
        { period_month: "2026-10", status: "closed", closed_by: "admin_test", snapshot_account_count: 3 },
      ],
    });
    expect(list.map((p) => p.periodMonth)).toEqual(["2026-10", "2026-09"]);
    expect(list[0].status).toBe("closed");
    expect(list[0].closedBy).toBe("admin_test");
    expect(list[0].snapshotAccountCount).toBe(3);
  });
});

describe("normalizeReadiness / describeReadiness", () => {
  const notReady = {
    period_month: "2026-11",
    can_close: false,
    blocking_period: "2026-11",
    openbill_count: 1,
    unbalanced_entry_count: 79,
    message: "Tutup buku 2026-11 ditolak: masih ada 1 open_bills dan 79 jurnal tidak seimbang",
  };

  test("normalizeReadiness memetakan field", () => {
    const r = normalizeReadiness(notReady);
    expect(r.canClose).toBe(false);
    expect(r.blockingPeriod).toBe("2026-11");
    expect(r.openbillCount).toBe(1);
    expect(r.unbalancedEntryCount).toBe(79);
  });

  test("describeReadiness menyusun headline + rincian saat gagal", () => {
    const info = describeReadiness(normalizeReadiness(notReady));
    expect(info.ok).toBe(false);
    expect(info.headline).toMatch(/ditolak/i);
    expect(info.details.some((d) => d.includes("1 open bill"))).toBe(true);
    expect(info.details.some((d) => d.includes("79 entri jurnal tidak seimbang"))).toBe(true);
  });

  test("describeReadiness sukses tanpa rincian", () => {
    const info = describeReadiness(normalizeReadiness({ period_month: "2026-10", can_close: true, message: "siap" }));
    expect(info.ok).toBe(true);
    expect(info.details).toEqual([]);
  });
});

describe("normalizeSnapshots + snapshotTotals", () => {
  const payload = {
    period_month: "2026-10",
    snapshots: [
      {
        account_code: "1-10001", account_name: "Kas Tunai", account_type: "asset",
        opening_debit: 0, opening_credit: 0, period_debit: 100, period_credit: 0,
        closing_debit: 100, closing_credit: 0, net_balance: 100, entry_count: 2, row_count: 2,
      },
      {
        account_code: "4-40000", account_name: "Pendapatan", account_type: "revenue",
        opening_debit: 0, opening_credit: 0, period_debit: 0, period_credit: 100,
        closing_debit: 0, closing_credit: 100, net_balance: -100, entry_count: 2, row_count: 2,
      },
    ],
  };

  test("memetakan seluruh kolom snapshot", () => {
    const result = normalizeSnapshots(payload);
    expect(result.accountCount).toBe(2);
    expect(result.snapshots[0].accountCode).toBe("1-10001");
    expect(result.snapshots[1].netBalance).toBe(-100);
  });

  test("menjumlahkan kolom numeric", () => {
    const totals = snapshotTotals(normalizeSnapshots(payload).snapshots);
    expect(totals.periodDebit).toBe(100);
    expect(totals.periodCredit).toBe(100);
    expect(totals.netBalance).toBe(0);
    expect(totals.entryCount).toBe(4);
  });
});

describe("canAttemptClose / confirmSummary / validateCloseNotes", () => {
  const openPeriod = { periodMonth: "2026-11", status: "open", snapshotAccountCount: 0 };
  const closedPeriod = { periodMonth: "2026-10", status: "closed", snapshotAccountCount: 3 };

  test("tombol tutup aktif hanya saat periode open + readiness canClose periode sama", () => {
    expect(canAttemptClose(openPeriod, normalizeReadiness({ period_month: "2026-11", can_close: true }))).toBe(true);
    expect(canAttemptClose(openPeriod, normalizeReadiness({ period_month: "2026-11", can_close: false }))).toBe(false);
    expect(canAttemptClose(openPeriod, normalizeReadiness({ period_month: "2026-10", can_close: true }))).toBe(false);
    expect(canAttemptClose(closedPeriod, normalizeReadiness({ period_month: "2026-10", can_close: true }))).toBe(false);
  });

  test("confirmSummary menampilkan periode/status/jumlah snapshot", () => {
    const summary = confirmSummary(closedPeriod);
    expect(summary.find((s) => s.key === "period").value).toBe("Oktober 2026");
    expect(summary.find((s) => s.key === "status").value).toBe("Tertutup");
  });

  test("validateCloseNotes menormalkan catatan kosong & menolak >500", () => {
    expect(validateCloseNotes("   ").value).toBeNull();
    expect(validateCloseNotes(" catatan ").value).toBe("catatan");
    expect(validateCloseNotes("x".repeat(501)).ok).toBe(false);
  });
});

const readSource = (relative) => fs.readFileSync(path.join(__dirname, relative), "utf8");

describe("ClosingBook.jsx — guard admin + alur endpoint & UI", () => {
  const source = readSource("../pages/finance/ClosingBook.jsx");

  test("membaca role admin dari AuthContext + notice non-admin", () => {
    expect(source).toContain("useAuth");
    expect(source).toContain("isAdminRole(user)");
    expect(source).toContain('data-testid="closing-book-notice"');
    expect(source).toContain("if (!isAdmin)");
  });

  test("memuat daftar periode dari endpoint accounting-periods", () => {
    expect(source).toContain('api.get("/finance/accounting-periods")');
  });

  test("mengecek kesiapan via endpoint readiness", () => {
    expect(source).toContain("`/finance/accounting-periods/${periodMonth}/readiness`");
    expect(source).toContain('data-testid="closing-book-check"');
    expect(source).toContain('data-testid="closing-book-readiness"');
  });

  test("menutup periode via endpoint close + modal konfirmasi", () => {
    expect(source).toContain("`/finance/accounting-periods/${selected}/close`");
    expect(source).toContain('data-testid="closing-book-confirm-dialog"');
    expect(source).toContain('data-testid="closing-book-confirm"');
    expect(source).toContain('data-testid="closing-book-notes"');
  });

  test("menampilkan tabel snapshot akun + tombol tutup bergantung kesiapan", () => {
    expect(source).toContain("`/finance/accounting-periods/${periodMonth}/snapshots`");
    expect(source).toContain('data-testid="closing-book-snapshots-table"');
    expect(source).toContain("canAttemptClose(selectedPeriod, readiness)");
  });
});

describe("nav.js & App.js — menu + rute admin-only", () => {
  const navSource = readSource("../lib/nav.js");
  const appSource = readSource("../App.js");

  test("menu Tutup Buku ada di FINANCE_NAV dengan roles ADMIN", () => {
    expect(navSource).toContain('to: "/admin/tutup-buku", label: "Tutup Buku"');
    expect(navSource).toMatch(/to: "\/admin\/tutup-buku"[\s\S]*?roles: ADMIN/);
  });

  test("menu ikut grup Keuangan & Akuntansi", () => {
    const keuangan = navSource.slice(navSource.indexOf('id: "keuangan"'));
    expect(keuangan).toContain('"/admin/tutup-buku"');
  });

  test("App.js mendaftarkan halaman + route-nya", () => {
    expect(appSource).toContain('import ClosingBook from "@/pages/finance/ClosingBook"');
    expect(appSource).toContain('"/admin/tutup-buku": ClosingBook');
  });
});
