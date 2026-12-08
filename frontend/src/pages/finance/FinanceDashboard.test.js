// Uji kontrak halaman Laporan Posisi Keuangan (Neraca) langsung dari sumbernya.
//
// Proyek ini tidak punya React Testing Library, jadi (seperti tes halaman lain
// di repo) kita membaca sumber komponen lewat `fs` dan mengunci perilaku yang
// mudah rusak saat refactor:
//  1. Filter tanggal adalah SATU input acuan "Per Tanggal" (bukan dua tanggal).
//  2. Seksi "Riwayat Jurnal Terbaru" SUDAH DIHAPUS dari Neraca (halaman Jurnal
//     lengkap dibuat terpisah), dan diganti tombol/link sekunder ke Jurnal.
//  3. PDF Neraca juga tidak lagi menyertakan tabel riwayat jurnal.
import fs from "fs";
import path from "path";

const DASHBOARD_SOURCE = fs.readFileSync(
  path.join(__dirname, "FinanceDashboard.jsx"),
  "utf8",
);
const PDF_SOURCE = fs.readFileSync(
  path.join(__dirname, "..", "..", "lib", "financePositionPdf.js"),
  "utf8",
);
const NAV_SOURCE = fs.readFileSync(
  path.join(__dirname, "..", "..", "lib", "nav.js"),
  "utf8",
);

describe("Neraca — filter tanggal acuan tunggal", () => {
  it('menyediakan satu input "Per Tanggal" tanpa rentang dua tanggal', () => {
    expect(DASHBOARD_SOURCE).toContain("Per Tanggal");
    expect(DASHBOARD_SOURCE).toContain('data-testid="neraca-as-of-date"');
    // Tidak ada lagi dua input tanggal (mulai/akhir).
    expect(DASHBOARD_SOURCE).not.toMatch(/Tanggal mulai/i);
    expect(DASHBOARD_SOURCE).not.toMatch(/Tanggal akhir/i);
    expect(DASHBOARD_SOURCE).not.toContain("startDate");
    expect(DASHBOARD_SOURCE).not.toContain("endDate");
  });

  it("mengirim parameter as_of_date ke endpoint posisi kumulatif", () => {
    expect(DASHBOARD_SOURCE).toContain('api.get("/v1/finance/position-summary"');
    expect(DASHBOARD_SOURCE).toContain("as_of_date: asOfDate");
  });
});

describe("Neraca — Riwayat Jurnal dihapus, ada tautan ke Jurnal", () => {
  it('tidak lagi memuat seksi "Riwayat Jurnal Terbaru"', () => {
    expect(DASHBOARD_SOURCE).not.toContain("Riwayat Jurnal Terbaru");
    // Data/state riwayat jurnal juga tidak lagi dipanggil di halaman ini.
    expect(DASHBOARD_SOURCE).not.toContain("recent-transactions");
    expect(DASHBOARD_SOURCE).not.toMatch(/const \[transactions/);
  });

  it("menambahkan tautan sekunder ke halaman Jurnal Transaksi", () => {
    expect(DASHBOARD_SOURCE).toContain('data-testid="neraca-journal-link"');
    expect(DASHBOARD_SOURCE).toMatch(/to="\/admin\/jurnal"/);
    // Tujuan tautan benar-benar punya rute terdaftar di nav.
    expect(NAV_SOURCE).toMatch(/to:\s*"\/admin\/jurnal"/);
  });
});

describe("PDF Neraca — tanpa tabel riwayat jurnal", () => {
  it("tidak menyertakan tabel riwayat jurnal dan parameter rentang tanggal", () => {
    expect(PDF_SOURCE).not.toContain("Riwayat Jurnal Terbaru");
    expect(PDF_SOURCE).not.toMatch(/params\.transactions/);
    expect(PDF_SOURCE).not.toMatch(/startDate/);
    expect(PDF_SOURCE).not.toMatch(/endDate/);
  });

  it("menampilkan ringkasan posisi + rincian aset/liabilitas-Ekuitas", () => {
    expect(PDF_SOURCE).toContain("Laporan Posisi Keuangan (Neraca)");
    expect(PDF_SOURCE).toContain("Rincian Aset");
    expect(PDF_SOURCE).toContain("Rincian Liabilitas & Ekuitas");
    // Halaman Neraca hanya butuh tanggal acuan tunggal.
    expect(PDF_SOURCE).toContain("asOfDate");
  });
});
