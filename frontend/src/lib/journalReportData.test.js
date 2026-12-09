// Uji helper murni + penjaga sumber (source-guard) untuk halaman Laporan
// Jurnal Umum. Catatan: proyek ini TIDAK memakai React Testing Library,
// sehingga perilaku komponen diverifikasi lewat pembacaan sumber (fs) dan
// helper murni diuji langsung. Import RELATIF (jest/CRA di sini tidak
// me-resolve alias `@/` untuk modul lib yang diuji).

import fs from "fs";
import path from "path";
import {
  JOURNAL_MAX_RANGE_DAYS,
  JOURNAL_MIN_SEARCH_LENGTH,
  accountTypeLabel,
  buildJournalUpdatePayload,
  describeJournalFilters,
  journalRangeDays,
  normalizeJournalReport,
  sourceTypeLabel,
  validateJournalFilters,
} from "./journalReportData";

describe("validateJournalFilters — filter wajib & lazy query", () => {
  test("tidak aktif tanpa filter apa pun", () => {
    const result = validateJournalFilters({ start: "", end: "", search: "" });
    expect(result.active).toBe(false);
    expect(result.error).toBeNull();
    expect(result.params).toEqual({});
  });

  test("menerima rentang tanggal valid (<= 31 hari)", () => {
    const result = validateJournalFilters({ start: "2026-11-01", end: "2026-11-10" });
    expect(result.active).toBe(true);
    expect(result.params).toEqual({ start: "2026-11-01", end: "2026-11-10" });
  });

  test("menolak rentang lebih dari 31 hari", () => {
    const result = validateJournalFilters({ start: "2026-01-01", end: "2026-03-01" });
    expect(result.active).toBe(false);
    expect(result.error).toMatch(/31 hari/i);
  });

  test("satu sisi tanggal diperlakukan sebagai rentang satu hari", () => {
    const result = validateJournalFilters({ start: "2026-11-05", end: "" });
    expect(result.active).toBe(true);
    expect(result.params).toEqual({ start: "2026-11-05", end: "2026-11-05" });
  });

  test("menolak pencarian di bawah 2 karakter", () => {
    const result = validateJournalFilters({ search: "a" });
    expect(result.active).toBe(false);
    expect(result.error).toMatch(new RegExp(`minimal ${JOURNAL_MIN_SEARCH_LENGTH}`, "i"));
  });

  test("menerima pencarian >= 2 karakter", () => {
    const result = validateJournalFilters({ search: "kas" });
    expect(result.active).toBe(true);
    expect(result.params.search).toBe("kas");
  });

  test("menerima filter nominal tepat/rentang", () => {
    expect(validateJournalFilters({ exactAmount: "50000" }).params.exact_amount).toBe(50000);
    const range = validateJournalFilters({ minAmount: "10000", maxAmount: "20000" });
    expect(range.params.min_amount).toBe(10000);
    expect(range.params.max_amount).toBe(20000);
  });

  test("menolak nominal maksimal lebih kecil dari minimal", () => {
    const result = validateJournalFilters({ minAmount: "20000", maxAmount: "10000" });
    expect(result.active).toBe(false);
    expect(result.error).toMatch(/maksimal tidak boleh lebih kecil/i);
  });

  test("menolak nominal negatif/tak valid", () => {
    const result = validateJournalFilters({ exactAmount: "-5" });
    expect(result.active).toBe(false);
    expect(result.error).toMatch(/angka positif/i);
  });
});

describe("journalRangeDays", () => {
  test("inklusif: hari sama = 1 hari", () => {
    expect(journalRangeDays("2026-11-01", "2026-11-01")).toBe(1);
  });
  test("31 hari inklusif", () => {
    expect(journalRangeDays("2026-11-01", "2026-12-01")).toBe(JOURNAL_MAX_RANGE_DAYS);
  });
  test("null bila salah satu kosong", () => {
    expect(journalRangeDays("", "2026-11-01")).toBeNull();
  });
});

describe("describeJournalFilters", () => {
  test("membuat chip untuk tiap filter terisi", () => {
    const chips = describeJournalFilters({ start: "2026-11-01", end: "2026-11-02", search: " kas ", exactAmount: "1000" });
    const keys = chips.map((chip) => chip.key);
    expect(keys).toEqual(["range", "search", "exact"]);
    expect(chips[1].label).toBe('"kas"');
  });
});

describe("labels", () => {
  test("sourceTypeLabel menandai manual vs otomatis", () => {
    expect(sourceTypeLabel(null)).toBe("Manual");
    expect(sourceTypeLabel("")).toBe("Manual");
    expect(sourceTypeLabel("manual_correction")).toBe("Manual");
    expect(sourceTypeLabel("purchase")).toBe("purchase");
  });
  test("accountTypeLabel menerjemahkan tipe akun", () => {
    expect(accountTypeLabel("asset")).toBe("Aset");
    expect(accountTypeLabel("revenue")).toBe("Pendapatan");
    expect(accountTypeLabel("")).toBe("—");
  });
});

describe("normalizeJournalReport", () => {
  test("null -> bentuk kosong tanpa error", () => {
    const report = normalizeJournalReport(null);
    expect(report.entries).toEqual([]);
    expect(report.summary.balanced).toBe(true);
    expect(report.active).toBe(false);
  });

  test("memetakan field snake_case + menghitung keseimbangan per entri", () => {
    const report = normalizeJournalReport({
      active: true,
      total_entries: 1,
      summary: { total_debit: 100, total_credit: 100, difference: 0, total_entries: 1, total_rows: 2 },
      entries: [{
        entry_id: "E1",
        entry_date: "2026-11-10",
        description: "Koreksi",
        source_type: null,
        is_manual: true,
        total_debit: 100,
        total_credit: 100,
        lines: [
          { account_code: "1-10001", account_name: "Kas", account_type: "asset", debit_amount: 100, credit_amount: 0 },
          { account_code: "4-40000", account_name: "Pendapatan", account_type: "revenue", debit_amount: 0, credit_amount: 100 },
        ],
      }],
    });
    expect(report.totalEntries).toBe(1);
    const entry = report.entries[0];
    expect(entry.entryId).toBe("E1");
    expect(entry.isManual).toBe(true);
    expect(entry.balanced).toBe(true);
    expect(entry.lines[0].accountCode).toBe("1-10001");
    expect(entry.lines[0].debit).toBe(100);
  });

  test("entri tidak seimbang ditandai balanced=false", () => {
    const report = normalizeJournalReport({ entries: [{ entry_id: "E2", total_debit: 100, total_credit: 90 }] });
    expect(report.entries[0].balanced).toBe(false);
  });
});

describe("buildJournalUpdatePayload", () => {
  const baseLines = [
    { accountCode: "1-10001", accountName: "Kas", debit: "100", credit: "" },
    { accountCode: "4-40000", accountName: "Pendapatan", debit: "", credit: "100" },
  ];

  test("menerima payload seimbang", () => {
    const result = buildJournalUpdatePayload({ entryDate: "2026-11-10", description: " Koreksi ", lines: baseLines });
    expect(result.ok).toBe(true);
    expect(result.body.description).toBe("Koreksi");
    expect(result.body.lines[0].debit).toBe(100);
    expect(result.body.lines[1].credit).toBe(100);
  });

  test("menolak bila tidak seimbang (selisih != 0)", () => {
    const result = buildJournalUpdatePayload({
      entryDate: "2026-11-10",
      description: "x",
      lines: [
        { accountName: "Kas", debit: "100", credit: "" },
        { accountName: "Pendapatan", debit: "", credit: "90" },
      ],
    });
    expect(result.ok).toBe(false);
    expect(result.error).toMatch(/selisih harus 0/i);
  });

  test("menolak baris dengan dua sisi sekaligus", () => {
    const result = buildJournalUpdatePayload({
      entryDate: "2026-11-10",
      description: "x",
      lines: [
        { accountName: "Kas", debit: "100", credit: "100" },
        { accountName: "Pendapatan", debit: "", credit: "100" },
      ],
    });
    expect(result.ok).toBe(false);
  });

  test("menolak kurang dari dua baris", () => {
    const result = buildJournalUpdatePayload({ entryDate: "2026-11-10", description: "x", lines: [baseLines[0]] });
    expect(result.ok).toBe(false);
  });
});

const readSource = (relative) => fs.readFileSync(path.join(__dirname, relative), "utf8");

describe("JournalReport.jsx — guard admin + lazy query + aksi terbatas", () => {
  const source = readSource("../pages/finance/JournalReport.jsx");

  test("membaca role admin dari AuthContext", () => {
    expect(source).toContain("useAuth");
    expect(source).toContain("isAdminRole(user)");
  });

  test("mengembalikan notice khusus saat non-admin (defense-in-depth)", () => {
    expect(source).toContain('data-testid="journal-report-notice"');
    expect(source).toContain("if (!isAdmin)");
  });

  test("lazy: state `active` awal false dan query hanya saat filter aktif", () => {
    expect(source).toContain("useState(false)");
    expect(source).toContain('data-testid="journal-report-empty-state"');
    expect(source).toContain("setActive(true)");
    expect(source).toContain("validation.active");
  });

  test("memuat via endpoint /reports/journal", () => {
    expect(source).toContain('api.get("/reports/journal"');
  });

  test("aksi Edit/Hapus hanya untuk admin DAN entri manual", () => {
    expect(source).toContain("isAdmin && entry.isManual");
    expect(source).toContain("journal-report-entry-${entry.entryId}-edit");
    expect(source).toContain("journal-report-entry-${entry.entryId}-delete");
    expect(source).toContain("Transaksi otomatis");
  });

  test("hapus memakai konfirmasi tegas (ketik entry_id)", () => {
    expect(source).toContain('api.delete(`/reports/journal/entries/${deleteTarget.entryId}`');
    expect(source).toContain("data-testid=\"journal-report-delete-confirm\"");
    expect(source).toContain("deleteConfirm.trim() !== deleteTarget.entryId");
  });

  test("edit memakai PUT + validasi seimbang sebelum submit", () => {
    expect(source).toContain('api.put(`/reports/journal/entries/${editTarget.entryId}`');
    expect(source).toContain("buildJournalUpdatePayload");
    expect(source).toContain("journal-report-edit-difference");
  });
});

describe("nav.js & App.js — menu + rute admin-only", () => {
  const navSource = readSource("../lib/nav.js");
  const appSource = readSource("../App.js");

  test("menu Laporan Jurnal Umum ada di FINANCE_NAV dengan roles ADMIN", () => {
    expect(navSource).toContain('to: "/admin/jurnal-umum", label: "Laporan Jurnal Umum"');
    expect(navSource).toMatch(/to: "\/admin\/jurnal-umum"[\s\S]*?roles: ADMIN/);
  });

  test("menu ikut grup Keuangan & Akuntansi", () => {
    const keuangan = navSource.slice(navSource.indexOf('id: "keuangan"'));
    expect(keuangan).toContain('"/admin/jurnal-umum"');
  });

  test("App.js mendaftarkan halaman + route-nya", () => {
    expect(appSource).toContain('import JournalReport from "@/pages/finance/JournalReport"');
    expect(appSource).toContain('"/admin/jurnal-umum": JournalReport');
  });
});
