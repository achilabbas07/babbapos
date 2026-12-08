import { jsPDF } from "jspdf";
import autoTable from "jspdf-autotable";

const currencyFormat = new Intl.NumberFormat("id-ID", {
  style: "currency",
  currency: "IDR",
  maximumFractionDigits: 0,
});

const formatCurrency = (value) => currencyFormat.format(Number(value) || 0);

const formatDateLabel = (value) => {
  if (!value) return "-";
  const parsed = new Date(`${value}T00:00:00`);
  if (Number.isNaN(parsed.getTime())) return String(value);
  return parsed.toLocaleDateString("id-ID", { dateStyle: "long" });
};

const safeNumber = (value) => {
  const amount = Number(value);
  return Number.isFinite(amount) ? amount : 0;
};

const accountTypeLabel = (type) => ({ liability: "Liabilitas", equity: "Ekuitas" }[type] || type || "-");

/**
 * Ekspor ringkasan posisi keuangan (neraca) ke PDF.
 *
 * Halaman Neraca hanya memuat posisi kumulatif (bukan mutasi per rentang
 * tanggal), sehingga tabel riwayat jurnal terbaru TIDAK lagi disertakan di
 * sini — riwayat jurnal lengkap tersedia di halaman Jurnal yang terpisah.
 *
 * @param {object} params
 * @param {object} params.position  Ringkasan posisi keuangan kumulatif.
 * @param {Array}  params.assetAccounts Akun aset pada neraca.
 * @param {Array}  params.liabilityEquityAccounts Akun liabilitas & ekuitas.
 * @param {string} params.asOfDate  Tanggal acuan "Per Tanggal" (YYYY-MM-DD).
 */
export function downloadFinancePositionPDF({
  position = {},
  assetAccounts = [],
  liabilityEquityAccounts = [],
  asOfDate,
}) {
  const pdf = new jsPDF({ orientation: "portrait", unit: "mm", format: "a4" });
  const pageWidth = pdf.internal.pageSize.getWidth();
  const pageHeight = pdf.internal.pageSize.getHeight();
  const margin = 14;

  pdf.setFont("helvetica", "bold");
  pdf.setFontSize(15);
  pdf.text("Warkop Babba POS", pageWidth / 2, 16, { align: "center" });
  pdf.setFontSize(12);
  pdf.text("Laporan Posisi Keuangan (Neraca)", pageWidth / 2, 23, { align: "center" });

  pdf.setFont("helvetica", "normal");
  pdf.setFontSize(9);
  pdf.text(`Posisi per: ${formatDateLabel(asOfDate)}`, pageWidth / 2, 29, { align: "center" });

  const summaryRows = [
    ["Total Kas & Bank", formatCurrency(position.cash_bank)],
    ["Persediaan", formatCurrency(position.inventory)],
    ["Total Aset", formatCurrency(position.total_assets)],
    ["Total Liabilitas", formatCurrency(position.total_liabilities)],
    ["Ekuitas (akun modal)", formatCurrency(position.equity_accounts)],
    ["Harga Pokok Penjualan (HPP)", formatCurrency(position.hpp)],
    ["Total Beban Operasional", formatCurrency(position.total_expense)],
    ["Laba Berjalan (kumulatif)", formatCurrency(position.net_profit)],
    ["Total Liabilitas & Ekuitas", formatCurrency(position.total_liabilities_equity)],
  ];

  autoTable(pdf, {
    startY: 35,
    head: [["Ringkasan Posisi Keuangan", "Nilai"]],
    body: summaryRows,
    theme: "grid",
    headStyles: { fillColor: [30, 64, 86], halign: "left" },
    styles: { font: "helvetica", fontSize: 9, cellPadding: 2.5 },
    columnStyles: {
      0: { cellWidth: 110 },
      1: { cellWidth: "auto", halign: "right" },
    },
    margin: { left: margin, right: margin },
  });

  const difference = safeNumber(position.difference);
  let cursorY = (pdf.lastAutoTable?.finalY || 35) + 6;
  pdf.setFontSize(9);
  if (Math.abs(difference) < 0.5) {
    pdf.setTextColor(22, 101, 52);
    pdf.text("Status: Seimbang (Aset = Liabilitas + Ekuitas)", margin, cursorY);
  } else {
    pdf.setTextColor(185, 28, 28);
    pdf.text(`Status: Selisih ${formatCurrency(difference)}`, margin, cursorY);
  }
  pdf.setTextColor(0, 0, 0);

  cursorY += 6;
  pdf.setFont("helvetica", "bold");
  pdf.setFontSize(11);
  pdf.text("Rincian Aset", margin, cursorY);
  pdf.setFont("helvetica", "normal");

  autoTable(pdf, {
    startY: cursorY + 3,
    head: [["Kode akun", "Nama akun", "Saldo akhir"]],
    body: (assetAccounts || []).map((row) => [
      row.account_code || "-",
      row.account_name || "-",
      formatCurrency(row.balance),
    ]),
    theme: "grid",
    headStyles: { fillColor: [30, 64, 86], halign: "left" },
    styles: { font: "helvetica", fontSize: 8.5, cellPadding: 2.2, overflow: "linebreak" },
    columnStyles: {
      0: { cellWidth: 26 },
      1: { cellWidth: "auto" },
      2: { cellWidth: 38, halign: "right" },
    },
    margin: { left: margin, right: margin },
  });

  cursorY = (pdf.lastAutoTable?.finalY || cursorY) + 8;
  pdf.setFont("helvetica", "bold");
  pdf.setFontSize(11);
  pdf.text("Rincian Liabilitas & Ekuitas", margin, cursorY);
  pdf.setFont("helvetica", "normal");

  autoTable(pdf, {
    startY: cursorY + 3,
    head: [["Kode akun", "Nama akun", "Kelompok", "Saldo akhir"]],
    body: (liabilityEquityAccounts || []).map((row) => [
      row.account_code || "-",
      row.account_name || "-",
      accountTypeLabel(row.account_type),
      formatCurrency(row.balance),
    ]),
    theme: "grid",
    headStyles: { fillColor: [30, 64, 86], halign: "left" },
    styles: { font: "helvetica", fontSize: 8.5, cellPadding: 2.2, overflow: "linebreak" },
    columnStyles: {
      0: { cellWidth: 26 },
      1: { cellWidth: "auto" },
      2: { cellWidth: 28 },
      3: { cellWidth: 38, halign: "right" },
    },
    margin: { left: margin, right: margin, bottom: 20 },
    didDrawPage: () => {
      const pageNumber = pdf.internal.getNumberOfPages();
      pdf.setFontSize(8);
      pdf.setTextColor(120, 120, 120);
      pdf.text(
        `Dicetak: ${new Date().toLocaleString("id-ID")}  |  Halaman ${pageNumber}`,
        pageWidth / 2,
        pageHeight - 8,
        { align: "center" },
      );
      pdf.setTextColor(0, 0, 0);
    },
  });

  const filenameDate = (asOfDate || new Date().toISOString().slice(0, 10)).replace(/[^0-9-]/g, "");
  pdf.save(`Neraca_Warkop_Babba_${filenameDate}.pdf`);
}
