// Helper MURNI (tanpa React/DOM/network) untuk halaman "Laporan Jurnal Umum".
//
// Dipakai untuk memvalidasi filter wajib (rentang tanggal <= 31 hari /
// pencarian teks >= 2 karakter / nominal), menyusun parameter query, dan
// menormalkan payload respons dari ``GET /api/reports/journal`` sehingga
// komponen halaman cukup merender bentuk yang stabil.

export const JOURNAL_MIN_SEARCH_LENGTH = 2;
export const JOURNAL_MAX_RANGE_DAYS = 31;
export const JOURNAL_PAGE_SIZE = 25;

const num = (value) => {
  const n = Number(value);
  return Number.isFinite(n) ? n : 0;
};

// Mengembalikan jumlah hari kalender inklusif antara dua tanggal YYYY-MM-DD.
// Nilai null bila salah satu tidak valid.
export function journalRangeDays(start, end) {
  if (!start || !end) return null;
  const a = new Date(`${start}T00:00:00Z`);
  const b = new Date(`${end}T00:00:00Z`);
  if (Number.isNaN(a.getTime()) || Number.isNaN(b.getTime())) return null;
  return Math.round((b.getTime() - a.getTime()) / 86400000) + 1;
}

const isBlank = (value) => value === undefined || value === null || `${value}`.trim() === "";

/**
 * Memvalidasi filter jurnal dan menyusun parameter query API.
 *
 * Mengembalikan `{ active, error, params }`:
 *  - `active` true bila minimal satu filter terisi (WAJIB sebelum query).
 *  - `error` berisi pesan bila filter terisi tapi tidak valid.
 *  - `params` siap dikirim sebagai query string (nilai kosong dibuang).
 */
export function validateJournalFilters({
  start = "",
  end = "",
  search = "",
  exactAmount = "",
  minAmount = "",
  maxAmount = "",
} = {}) {
  const params = {};
  const term = `${search ?? ""}`.trim();

  if (!isBlank(term) && term.length < JOURNAL_MIN_SEARCH_LENGTH) {
    return {
      active: false,
      error: `Pencarian minimal ${JOURNAL_MIN_SEARCH_LENGTH} karakter.`,
      params: {},
    };
  }

  const amountFields = [
    ["exact_amount", exactAmount],
    ["min_amount", minAmount],
    ["max_amount", maxAmount],
  ];
  const parsedAmount = {};
  for (const [key, raw] of amountFields) {
    if (isBlank(raw)) continue;
    const value = Number(raw);
    if (!Number.isFinite(value) || value < 0) {
      return { active: false, error: "Nominal filter harus berupa angka positif.", params: {} };
    }
    parsedAmount[key] = value;
  }
  if (
    parsedAmount.max_amount !== undefined &&
    parsedAmount.min_amount !== undefined &&
    parsedAmount.max_amount < parsedAmount.min_amount
  ) {
    return {
      active: false,
      error: "Nominal maksimal tidak boleh lebih kecil dari nominal minimal.",
      params: {},
    };
  }

  // Rentang tanggal: satu sisi saja diperlakukan sebagai rentang satu hari
  // (selaras dengan backend) sehingga batas maksimal tetap terpenuhi.
  let rangeStart = `${start || ""}`.trim();
  let rangeEnd = `${end || ""}`.trim();
  if (rangeStart || rangeEnd) {
    rangeStart = rangeStart || rangeEnd;
    rangeEnd = rangeEnd || rangeStart;
    const days = journalRangeDays(rangeStart, rangeEnd);
    if (days === null) {
      return { active: false, error: "Format tanggal filter tidak valid.", params: {} };
    }
    if (days < 1) {
      return {
        active: false,
        error: "Tanggal akhir tidak boleh lebih awal dari tanggal mulai.",
        params: {},
      };
    }
    if (days > JOURNAL_MAX_RANGE_DAYS) {
      return {
        active: false,
        error: `Rentang tanggal maksimal ${JOURNAL_MAX_RANGE_DAYS} hari per pencarian.`,
        params: {},
      };
    }
    params.start = rangeStart;
    params.end = rangeEnd;
  }

  if (term) params.search = term;
  if (parsedAmount.exact_amount !== undefined) params.exact_amount = parsedAmount.exact_amount;
  if (parsedAmount.min_amount !== undefined) params.min_amount = parsedAmount.min_amount;
  if (parsedAmount.max_amount !== undefined) params.max_amount = parsedAmount.max_amount;

  const active = Boolean(params.start || params.search || parsedAmount.exact_amount !== undefined
    || parsedAmount.min_amount !== undefined || parsedAmount.max_amount !== undefined);

  return { active, error: null, params };
}

const maskAmount = (value) => `${value ?? ""}`.trim();

/** Ringkas chip filter aktif yang sedang dipakai (untuk tampilan ringkasan). */
export function describeJournalFilters(filters = {}) {
  const chips = [];
  if (filters.start || filters.end) {
    chips.push({
      key: "range",
      label: `${filters.start || "…"} → ${filters.end || "…"}`,
    });
  }
  if (!isBlank(filters.search)) chips.push({ key: "search", label: `"${`${filters.search}`.trim()}"` });
  if (!isBlank(filters.exactAmount)) chips.push({ key: "exact", label: `= ${maskAmount(filters.exactAmount)}` });
  if (!isBlank(filters.minAmount)) chips.push({ key: "min", label: `≥ ${maskAmount(filters.minAmount)}` });
  if (!isBlank(filters.maxAmount)) chips.push({ key: "max", label: `≤ ${maskAmount(filters.maxAmount)}` });
  return chips;
}

const normalizeLine = (line) => ({
  accountCode: line?.account_code ?? line?.accountCode ?? null,
  accountName: line?.account_name ?? line?.accountName ?? "",
  accountType: line?.account_type ?? line?.accountType ?? "",
  description: line?.description ?? "",
  debit: num(line?.debit_amount ?? line?.debit),
  credit: num(line?.credit_amount ?? line?.credit),
});

const normalizeEntry = (entry) => {
  const totalDebit = num(entry?.total_debit ?? entry?.totalDebit);
  const totalCredit = num(entry?.total_credit ?? entry?.totalCredit);
  const difference = num(entry?.difference ?? totalDebit - totalCredit);
  return {
    entryId: entry?.entry_id ?? entry?.entryId ?? "",
    entryDate: entry?.entry_date ?? entry?.entryDate ?? null,
    transactionDate: entry?.transaction_date ?? entry?.transactionDate ?? null,
    description: entry?.description ?? "",
    sourceType: entry?.source_type ?? entry?.sourceType ?? null,
    referenceNumber: entry?.reference_number ?? entry?.referenceNumber ?? null,
    isManual: Boolean(entry?.is_manual ?? entry?.isManual),
    lineCount: Number(entry?.line_count ?? entry?.lineCount ?? 0),
    totalDebit,
    totalCredit,
    difference,
    balanced: Math.abs(difference) < 0.01,
    lines: (entry?.lines || []).map(normalizeLine),
  };
};

/** Menormalkan payload ``GET /api/reports/journal``. `null` bila tanpa data. */
export function normalizeJournalReport(data) {
  if (!data) {
    return {
      active: false,
      filters: {},
      limit: JOURNAL_PAGE_SIZE,
      offset: 0,
      totalEntries: 0,
      returnedEntries: 0,
      totalRows: 0,
      hasMore: false,
      summary: { totalDebit: 0, totalCredit: 0, difference: 0, balanced: true, totalEntries: 0, totalRows: 0 },
      entries: [],
    };
  }
  const summary = data.summary || {};
  return {
    active: Boolean(data.active),
    filters: data.filters || {},
    limit: Number(data.limit ?? JOURNAL_PAGE_SIZE),
    offset: Number(data.offset ?? 0),
    totalEntries: Number(data.total_entries ?? data.totalEntries ?? 0),
    returnedEntries: Number(data.returned_entries ?? data.returnedEntries ?? 0),
    totalRows: Number(data.total_rows ?? data.totalRows ?? 0),
    hasMore: Boolean(data.has_more ?? data.hasMore),
    summary: {
      totalDebit: num(summary.total_debit ?? summary.totalDebit),
      totalCredit: num(summary.total_credit ?? summary.totalCredit),
      difference: num(summary.difference),
      balanced: Math.abs(num(summary.difference)) < 0.01,
      totalEntries: Number(summary.total_entries ?? summary.totalEntries ?? 0),
      totalRows: Number(summary.total_rows ?? summary.totalRows ?? 0),
    },
    entries: (data.entries || []).map(normalizeEntry),
  };
}

const ACCOUNT_TYPE_LABELS = {
  asset: "Aset",
  liability: "Liabilitas",
  equity: "Ekuitas",
  revenue: "Pendapatan",
  expense: "Beban",
};

/** Label Indonesia untuk tipe akun; fallback ke nilai mentah. */
export function accountTypeLabel(type) {
  return ACCOUNT_TYPE_LABELS[`${type ?? ""}`.toLowerCase()] || (type || "—");
}

/** Label sumber jurnal: manual vs otomatis (mis. purchase/POS). */
export function sourceTypeLabel(sourceType) {
  const value = `${sourceType ?? ""}`.trim();
  if (!value || value.toLowerCase() === "manual_correction") return "Manual";
  return value;
}

/**
 * Menyusun payload koreksi (PUT) dari state form edit.
 * Mengembalikan `{ ok, error, body }`.
 */
export function buildJournalUpdatePayload({ entryDate, description, lines = [] } = {}) {
  if (!entryDate) return { ok: false, error: "Tanggal entri wajib diisi.", body: null };
  if (isBlank(description)) return { ok: false, error: "Keterangan jurnal wajib diisi.", body: null };

  const rows = lines.map((line) => ({
    accountCode: (line.accountCode || "").trim() || null,
    accountName: (line.accountName || "").trim(),
    debit: num(line.debit),
    credit: num(line.credit),
  }));
  if (rows.length < 2) {
    return { ok: false, error: "Minimal dua baris akun untuk satu entri jurnal.", body: null };
  }
  for (const row of rows) {
    if (!row.accountName) return { ok: false, error: "Nama akun setiap baris wajib diisi.", body: null };
    if ((row.debit > 0) === (row.credit > 0)) {
      return { ok: false, error: "Setiap baris harus berisi tepat satu nominal debit/kredit.", body: null };
    }
  }
  const totalDebit = rows.reduce((sum, row) => sum + row.debit, 0);
  const totalCredit = rows.reduce((sum, row) => sum + row.credit, 0);
  if (Math.abs(totalDebit - totalCredit) >= 0.01) {
    return {
      ok: false,
      error: "Total debit harus sama dengan total kredit (selisih harus 0).",
      body: null,
    };
  }
  return {
    ok: true,
    error: null,
    body: { entryDate, description: description.trim(), lines: rows },
  };
}
