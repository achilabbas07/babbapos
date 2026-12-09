// Helper MURNI (tanpa React/DOM/network) untuk halaman "Tutup Buku".
//
// Dipakai untuk: menormalkan payload endpoint Tutup Buku (periode, readiness,
// snapshot), memformat label periode bulan, dan menjumlahkan kolom snapshot
// agar komponen halaman cukup merender bentuk yang stabil.

export const PERIOD_STATUS_OPEN = "open";
export const PERIOD_STATUS_CLOSED = "closed";

const MONTH_NAMES = [
  "Januari", "Februari", "Maret", "April", "Mei", "Juni",
  "Juli", "Agustus", "September", "Oktober", "November", "Desember",
];

export const MONTH_OPTIONS = MONTH_NAMES.map((label, index) => ({
  value: String(index + 1).padStart(2, "0"),
  label,
}));

const num = (value) => {
  const n = Number(value);
  return Number.isFinite(n) ? n : 0;
};

const isBlank = (value) => value === undefined || value === null || `${value}`.trim() === "";

/** True bila string berpola ``YYYY-MM`` (bulan 01..12). */
export function isValidPeriodMonth(periodMonth) {
  return /^\d{4}-(0[1-9]|1[0-2])$/.test(`${periodMonth ?? ""}`.trim());
}

/** Menyusun ``YYYY-MM`` dari tahun + bulan; null bila tidak valid. */
export function buildPeriodMonth(year, month) {
  const y = `${year ?? ""}`.trim();
  const m = `${month ?? ""}`.trim().padStart(2, "0");
  const value = `${y}-${m}`;
  return isValidPeriodMonth(value) ? value : null;
}

/** Label Indonesia untuk satu periode, mis. ``2026-11`` -> ``November 2026``. */
export function formatPeriodLabel(periodMonth) {
  const value = `${periodMonth ?? ""}`.trim();
  const match = /^(\d{4})-(0[1-9]|1[0-2])$/.exec(value);
  if (!match) return value || "—";
  return `${MONTH_NAMES[Number(match[2]) - 1]} ${match[1]}`;
}

/** Label status periode. */
export function periodStatusLabel(status) {
  return `${status ?? ""}`.trim().toLowerCase() === PERIOD_STATUS_CLOSED ? "Tertutup" : "Terbuka";
}

/** Kelas warna Tailwind untuk badge status periode. */
export function periodStatusTone(status) {
  return `${status ?? ""}`.trim().toLowerCase() === PERIOD_STATUS_CLOSED
    ? "bg-emerald-100 text-emerald-800"
    : "bg-amber-100 text-amber-800";
}

const normalizePeriod = (row) => ({
  periodMonth: row?.period_month ?? row?.periodMonth ?? "",
  periodStart: row?.period_start ?? row?.periodStart ?? null,
  periodEnd: row?.period_end ?? row?.periodEnd ?? null,
  status: `${row?.status ?? PERIOD_STATUS_OPEN}`.toLowerCase() === PERIOD_STATUS_CLOSED
    ? PERIOD_STATUS_CLOSED
    : PERIOD_STATUS_OPEN,
  closedAt: row?.closed_at ?? row?.closedAt ?? null,
  closedBy: row?.closed_by ?? row?.closedBy ?? null,
  notes: row?.notes ?? "",
  reopenedAt: row?.reopened_at ?? row?.reopenedAt ?? null,
  reopenedBy: row?.reopened_by ?? row?.reopenedBy ?? null,
  snapshotAccountCount: Number(row?.snapshot_account_count ?? row?.snapshotAccountCount ?? 0),
});

/** Menormalkan daftar periode; terurut menurun (periode terbaru dahulu). */
export function normalizePeriods(data) {
  const list = (data?.periods || data || []).map(normalizePeriod);
  return list.sort((a, b) => `${b.periodMonth}`.localeCompare(`${a.periodMonth}`));
}

/** Menormalkan payload readiness (``GET .../readiness``). */
export function normalizeReadiness(data) {
  if (!data) return null;
  return {
    periodMonth: data.period_month ?? data.periodMonth ?? "",
    canClose: Boolean(data.can_close ?? data.canClose),
    blockingPeriod: data.blocking_period ?? data.blockingPeriod ?? null,
    openbillCount: Number(data.openbill_count ?? data.openbillCount ?? 0),
    unbalancedEntryCount: Number(data.unbalanced_entry_count ?? data.unbalancedEntryCount ?? 0),
    message: data.message ?? "",
  };
}

const normalizeSnapshotRow = (row) => ({
  accountCode: row?.account_code ?? row?.accountCode ?? null,
  accountName: row?.account_name ?? row?.accountName ?? "",
  accountType: row?.account_type ?? row?.accountType ?? "",
  openingDebit: num(row?.opening_debit ?? row?.openingDebit),
  openingCredit: num(row?.opening_credit ?? row?.openingCredit),
  periodDebit: num(row?.period_debit ?? row?.periodDebit),
  periodCredit: num(row?.period_credit ?? row?.periodCredit),
  closingDebit: num(row?.closing_debit ?? row?.closingDebit),
  closingCredit: num(row?.closing_credit ?? row?.closingCredit),
  netBalance: num(row?.net_balance ?? row?.netBalance),
  entryCount: Number(row?.entry_count ?? row?.entryCount ?? 0),
  rowCount: Number(row?.row_count ?? row?.rowCount ?? 0),
});

/** Menormalkan payload snapshot (``GET .../snapshots``). */
export function normalizeSnapshots(data) {
  if (!data) return { periodMonth: "", accountCount: 0, snapshots: [] };
  return {
    periodMonth: data.period_month ?? data.periodMonth ?? "",
    accountCount: Number(data.account_count ?? data.accountCount ?? (data.snapshots || []).length),
    snapshots: (data.snapshots || []).map(normalizeSnapshotRow),
  };
}

/** Menjumlahkan seluruh kolom numeric snapshot (footer tabel ringkasan). */
export function snapshotTotals(rows = []) {
  return rows.reduce(
    (total, row) => ({
      openingDebit: total.openingDebit + num(row.openingDebit),
      openingCredit: total.openingCredit + num(row.openingCredit),
      periodDebit: total.periodDebit + num(row.periodDebit),
      periodCredit: total.periodCredit + num(row.periodCredit),
      closingDebit: total.closingDebit + num(row.closingDebit),
      closingCredit: total.closingCredit + num(row.closingCredit),
      netBalance: total.netBalance + num(row.netBalance),
      entryCount: total.entryCount + Number(row.entryCount || 0),
      rowCount: total.rowCount + Number(row.rowCount || 0),
    }),
    {
      openingDebit: 0, openingCredit: 0, periodDebit: 0, periodCredit: 0,
      closingDebit: 0, closingCredit: 0, netBalance: 0, entryCount: 0, rowCount: 0,
    },
  );
}

/**
 * Menyusun pesan ringkas hasil pengecekan kesiapan (dipakai di UI).
 * Mengembalikan ``{ ok, headline, details[] }``.
 */
export function describeReadiness(readiness) {
  if (!readiness) return { ok: false, headline: "Belum ada hasil pengecekan.", details: [] };
  if (readiness.canClose) {
    return { ok: true, headline: readiness.message || "Periode siap untuk tutup buku.", details: [] };
  }
  const details = [];
  if (readiness.blockingPeriod) details.push(`Periode penghambat: ${formatPeriodLabel(readiness.blockingPeriod)}.`);
  if (readiness.openbillCount > 0) details.push(`${readiness.openbillCount} open bill belum selesai.`);
  if (readiness.unbalancedEntryCount > 0) details.push(`${readiness.unbalancedEntryCount} entri jurnal tidak seimbang.`);
  return { ok: false, headline: readiness.message || "Periode belum siap ditutup.", details };
}

/** Chip ringkas periode terpilih untuk ditampilkan pada modal konfirmasi. */
export function confirmSummary(period) {
  if (!period) return [];
  return [
    { key: "period", label: "Periode", value: formatPeriodLabel(period.periodMonth) },
    { key: "status", label: "Status saat ini", value: periodStatusLabel(period.status) },
    { key: "snapshots", label: "Akun snapshot tersimpan", value: `${period.snapshotAccountCount}` },
  ];
}

/** True bila tombol "Tutup Buku" boleh aktif untuk periode ini. */
export function canAttemptClose(period, readiness) {
  if (!period) return false;
  if (period.status === PERIOD_STATUS_CLOSED) return false;
  if (!readiness || readiness.periodMonth !== period.periodMonth) return false;
  return Boolean(readiness.canClose);
}

/** Validasi catatan opsional (maks 500 karakter) sebelum mengirim. */
export function validateCloseNotes(notes) {
  const value = `${notes ?? ""}`;
  if (value.length > 500) return { ok: false, error: "Catatan maksimal 500 karakter." };
  return { ok: true, error: null, value: isBlank(value) ? null : value.trim() };
}
