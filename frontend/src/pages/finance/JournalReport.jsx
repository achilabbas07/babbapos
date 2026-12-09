import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AlertTriangle, Pencil, RotateCw, Search, Trash2 } from "lucide-react";
import { toast } from "sonner";
import { api, errMsg, rp, todayStr, daysAgoStr } from "@/lib/api";
import { useAuth } from "@/context/AuthContext";
import { isAdminRole } from "@/lib/openBillDisplay";
import { PageHeader, StatCard, Empty } from "@/components/PageHeader";
import { FinanceError } from "./FinanceShared";
import { Button } from "@/components/ui/button";
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import {
  AlertDialog, AlertDialogContent, AlertDialogDescription, AlertDialogFooter,
  AlertDialogHeader, AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import {
  JOURNAL_PAGE_SIZE,
  accountTypeLabel,
  buildJournalUpdatePayload,
  describeJournalFilters,
  normalizeJournalReport,
  sourceTypeLabel,
  validateJournalFilters,
} from "@/lib/journalReportData";

// Batas jumlah baris yang dirender sekaligus sebagai jaring pengaman tampilan
// (endpoint sudah mem-batasi lewat limit/offset, ini hanya pengaman ekstra).
const MAX_RENDERED_LINES = 2000;

const emptyFilters = () => ({
  start: daysAgoStr(6),
  end: todayStr(),
  search: "",
  exactAmount: "",
  minAmount: "",
  maxAmount: "",
});

const emptyEditForm = () => ({ entryDate: "", description: "", lines: [] });

const fmtEntryDate = (iso) => {
  if (!iso) return "—";
  const [y, m, d] = `${iso}`.split("-");
  if (!y || !m || !d) return `${iso}`;
  return `${d}/${m}/${y}`;
};

const amountInCents = (value) => Math.round((Number(value) || 0) * 100);

export default function JournalReport() {
  const { user } = useAuth();
  const isAdmin = isAdminRole(user);

  const [filters, setFilters] = useState(emptyFilters);
  // WAJIB: `active` awal false sehingga halaman TIDAK melakukan fetch saat
  // pertama kali dibuka. Query hanya jalan setelah filter valid & `active`.
  const [active, setActive] = useState(false);
  const [report, setReport] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [offset, setOffset] = useState(0);

  const [accounts, setAccounts] = useState([]);
  const [editTarget, setEditTarget] = useState(null);
  const [editForm, setEditForm] = useState(emptyEditForm);
  const [savingEdit, setSavingEdit] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState(null);
  const [deleteConfirm, setDeleteConfirm] = useState("");
  const [deleting, setDeleting] = useState(false);

  // Menyimpan parameter query TERAKHIR yang benar-benar dieksekusi agar tombol
  // "Muat ulang" / refresh setelah edit memakai filter yang sama.
  const appliedParamsRef = useRef(null);

  const validation = useMemo(() => validateJournalFilters(filters), [filters]);
  const chips = useMemo(() => describeJournalFilters(filters), [filters]);

  const load = useCallback(async (params, nextOffset = 0) => {
    setLoading(true);
    setError("");
    try {
      const { data } = await api.get("/reports/journal", { params: { ...params, offset: nextOffset } });
      setReport(normalizeJournalReport(data));
      setOffset(nextOffset);
      appliedParamsRef.current = params;
    } catch (e) {
      setError(errMsg(e));
      toast.error(errMsg(e));
    } finally {
      setLoading(false);
    }
  }, []);

  // Muat daftar akun (untuk pilihan akun pada dialog edit). Best-effort.
  useEffect(() => {
    if (!isAdmin) return;
    let cancelled = false;
    api.get("/finance/accounts")
      .then(({ data }) => { if (!cancelled) setAccounts(data || []); })
      .catch(() => { /* pilihan akun opsional; edit tetap bisa pakai kode/nama */ });
    return () => { cancelled = true; };
  }, [isAdmin]);

  const applyFilter = () => {
    if (validation.error) {
      toast.error(validation.error);
      return;
    }
    if (!validation.active) {
      toast.error("Isi minimal satu filter terlebih dahulu.");
      return;
    }
    setActive(true);
    load(validation.params, 0);
  };

  const clearFilters = () => {
    setActive(false);
    setReport(null);
    setOffset(0);
    appliedParamsRef.current = null;
    setFilters(emptyFilters());
  };

  const refresh = () => {
    if (!appliedParamsRef.current) return;
    load(appliedParamsRef.current, offset);
  };

  const goToOffset = (next) => {
    if (!appliedParamsRef.current || next < 0) return;
    load(appliedParamsRef.current, next);
  };

  // --- Edit ------------------------------------------------------------
  const openEdit = (entry) => {
    setEditTarget(entry);
    setEditForm({
      entryDate: entry.entryDate || "",
      description: entry.description || "",
      lines: entry.lines.map((line) => ({
        accountCode: line.accountCode || "",
        accountName: line.accountName || "",
        accountType: line.accountType || "",
        debit: line.debit ? String(line.debit) : "",
        credit: line.credit ? String(line.credit) : "",
      })),
    });
  };

  const updateEditLine = (index, key, value) => {
    setEditForm((current) => ({
      ...current,
      lines: current.lines.map((line, lineIndex) => {
        if (lineIndex !== index) return line;
        if (key === "accountCode") {
          const account = accounts.find((a) => a.account_code === value);
          return {
            ...line,
            accountCode: value,
            accountName: account?.account_name || line.accountName,
            accountType: account?.account_type || line.accountType,
          };
        }
        return { ...line, [key]: value };
      }),
    }));
  };

  const editTotals = useMemo(() => {
    const debit = editForm.lines.reduce((sum, line) => sum + amountInCents(line.debit), 0);
    const credit = editForm.lines.reduce((sum, line) => sum + amountInCents(line.credit), 0);
    return { debit, credit, balanced: debit === credit };
  }, [editForm]);

  // Pilihan akun pada dialog edit: gabungkan daftar Chart of Accounts dengan akun
  // yang ADA di baris entri (supaya baris lama tetap tampil meski daftar CoA
  // belum termuat / tidak sinkron). Tetap read-only terhadap data master.
  const editAccountOptions = useMemo(() => {
    const known = new Set();
    const extras = [];
    for (const line of editForm.lines) {
      if (line.accountCode && !accounts.some((a) => a.account_code === line.accountCode) && !known.has(line.accountCode)) {
        known.add(line.accountCode);
        extras.push({
          account_code: line.accountCode,
          account_name: line.accountName || line.accountCode,
          account_type: line.accountType || "",
        });
      }
    }
    return [...extras, ...accounts];
  }, [accounts, editForm.lines]);

  const saveEdit = async (event) => {
    event.preventDefault();
    const built = buildJournalUpdatePayload(editForm);
    if (!built.ok) {
      toast.error(built.error);
      return;
    }
    setSavingEdit(true);
    try {
      await api.put(`/reports/journal/entries/${editTarget.entryId}`, built.body);
      toast.success("Entri jurnal berhasil diperbarui.");
      setEditTarget(null);
      refresh();
    } catch (e) {
      toast.error(errMsg(e));
    } finally {
      setSavingEdit(false);
    }
  };

  // --- Hapus -----------------------------------------------------------
  const confirmDelete = async () => {
    if (!deleteTarget) return;
    if (deleteConfirm.trim() !== deleteTarget.entryId) {
      toast.error("Ketik ID entri persis seperti yang ditampilkan untuk menghapus.");
      return;
    }
    setDeleting(true);
    try {
      await api.delete(`/reports/journal/entries/${deleteTarget.entryId}`, {
        data: { confirm: deleteConfirm.trim() },
      });
      toast.success("Entri jurnal berhasil dihapus.");
      setDeleteTarget(null);
      setDeleteConfirm("");
      refresh();
    } catch (e) {
      toast.error(errMsg(e));
    } finally {
      setDeleting(false);
    }
  };

  // Guard halaman (defense-in-depth): non-admin tidak pernah melihat data.
  if (!isAdmin) {
    return (
      <div>
        <PageHeader title="Laporan Jurnal Umum" subtitle="Audit & rekonsiliasi buku besar (khusus admin)." />
        <div data-testid="journal-report-notice" className="rounded-2xl border border-destructive/40 bg-destructive/5 p-6 text-sm text-destructive">
          Halaman ini hanya dapat diakses oleh admin.
        </div>
      </div>
    );
  }

  const entries = report?.entries || [];
  const summary = report?.summary;

  return (
    <div>
      <PageHeader
        title="Laporan Jurnal Umum"
        subtitle="Audit & rekonsiliasi buku besar (general_ledger). Isi minimal satu filter untuk menampilkan data."
      >
        <button
          type="button"
          data-testid="journal-report-refresh"
          onClick={refresh}
          disabled={!active}
          className="inline-flex h-10 items-center gap-2 rounded-lg border border-border px-3 text-sm text-muted-foreground hover:bg-secondary disabled:opacity-50"
        >
          <RotateCw className={`h-4 w-4 ${loading ? "animate-spin" : ""}`} /> Muat ulang
        </button>
      </PageHeader>

      {/* Empty state + panduan sebelum query dieksekusi. */}
      {!active && (
        <div
          data-testid="journal-report-empty-state"
          className="mb-5 flex items-start gap-3 rounded-2xl border border-dashed border-border bg-card px-5 py-6 text-sm text-muted-foreground"
        >
          <Search className="mt-0.5 h-5 w-5 shrink-0" />
          <div className="space-y-1">
            <p className="font-medium text-foreground">Belum ada data ditampilkan.</p>
            <p>
              Data jurnal tidak dimuat otomatis. Isi salah satu filter berikut lalu tekan
              <span className="font-semibold text-foreground"> Terapkan Filter</span>:
            </p>
            <ul className="ml-4 list-disc space-y-0.5">
              <li>Rentang tanggal (maksimal 31 hari per pencarian).</li>
              <li>Pencarian teks minimal 2 karakter (keterangan, nama/kode akun, ID entri).</li>
              <li>Nominal (nilai tepat, atau rentang minimal/maksimal).</li>
            </ul>
          </div>
        </div>
      )}

      {/* Panel filter */}
      <div data-testid="journal-report-filter-panel" className="mb-5 rounded-2xl border border-border bg-card p-4">
        <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-4">
          <label className="space-y-1.5 text-sm font-medium text-muted-foreground">
            Tanggal mulai
            <input
              data-testid="journal-report-start"
              type="date"
              value={filters.start}
              max={filters.end || undefined}
              onChange={(e) => setFilters((c) => ({ ...c, start: e.target.value }))}
              className="h-11 w-full rounded-lg border border-border bg-background px-3 text-base text-foreground"
            />
          </label>
          <label className="space-y-1.5 text-sm font-medium text-muted-foreground">
            Tanggal akhir
            <input
              data-testid="journal-report-end"
              type="date"
              value={filters.end}
              min={filters.start || undefined}
              onChange={(e) => setFilters((c) => ({ ...c, end: e.target.value }))}
              className="h-11 w-full rounded-lg border border-border bg-background px-3 text-base text-foreground"
            />
          </label>
          <label className="space-y-1.5 text-sm font-medium text-muted-foreground md:col-span-2">
            Pencarian teks (min. 2 karakter)
            <div className="relative">
              <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
              <input
                data-testid="journal-report-search"
                type="search"
                value={filters.search}
                onChange={(e) => setFilters((c) => ({ ...c, search: e.target.value }))}
                placeholder="Keterangan, nama/kode akun, atau ID entri…"
                className="h-11 w-full rounded-lg border border-border bg-background pl-9 pr-3 text-base text-foreground"
              />
            </div>
          </label>
          <label className="space-y-1.5 text-sm font-medium text-muted-foreground">
            Nominal tepat (Rp)
            <input
              data-testid="journal-report-exact-amount"
              type="number" min="0" step="0.01"
              value={filters.exactAmount}
              onChange={(e) => setFilters((c) => ({ ...c, exactAmount: e.target.value }))}
              className="h-11 w-full rounded-lg border border-border bg-background px-3 text-right font-mono text-base text-foreground"
            />
          </label>
          <label className="space-y-1.5 text-sm font-medium text-muted-foreground">
            Nominal minimal (Rp)
            <input
              data-testid="journal-report-min-amount"
              type="number" min="0" step="0.01"
              value={filters.minAmount}
              onChange={(e) => setFilters((c) => ({ ...c, minAmount: e.target.value }))}
              className="h-11 w-full rounded-lg border border-border bg-background px-3 text-right font-mono text-base text-foreground"
            />
          </label>
          <label className="space-y-1.5 text-sm font-medium text-muted-foreground">
            Nominal maksimal (Rp)
            <input
              data-testid="journal-report-max-amount"
              type="number" min="0" step="0.01"
              value={filters.maxAmount}
              onChange={(e) => setFilters((c) => ({ ...c, maxAmount: e.target.value }))}
              className="h-11 w-full rounded-lg border border-border bg-background px-3 text-right font-mono text-base text-foreground"
            />
          </label>
          <div className="flex items-end gap-2">
            <Button type="button" data-testid="journal-report-apply" onClick={applyFilter} className="h-11 flex-1">
              Terapkan Filter
            </Button>
            <Button type="button" variant="outline" data-testid="journal-report-clear" onClick={clearFilters} className="h-11">
              Bersihkan
            </Button>
          </div>
        </div>
        {validation.error && (
          <p className="mt-3 flex items-center gap-1.5 text-sm text-destructive">
            <AlertTriangle className="h-4 w-4" /> {validation.error}
          </p>
        )}
        {chips.length > 0 && (
          <div data-testid="journal-report-applied-filters" className="mt-3 flex flex-wrap items-center gap-2 border-t border-border pt-3">
            <span className="text-xs uppercase tracking-wider text-muted-foreground">Filter aktif:</span>
            {chips.map((chip) => (
              <span key={chip.key} className="rounded-full bg-secondary px-3 py-1 text-xs font-medium">{chip.label}</span>
            ))}
          </div>
        )}
      </div>

      {/* Ringkasan hanya untuk hasil filter yang aktif. */}
      {active && (
        <div className="mb-5 grid gap-4 sm:grid-cols-3">
          <StatCard
            label="Total Debit (hasil filter)"
            value={rp(summary?.totalDebit ?? 0)}
            hint={`${summary?.totalEntries ?? 0} entri · ${summary?.totalRows ?? 0} baris`}
            testid="journal-report-total-debit"
          />
          <StatCard
            label="Total Kredit (hasil filter)"
            value={rp(summary?.totalCredit ?? 0)}
            hint="Nilai efektif kredit (coalesce credit_amount/credit)"
            testid="journal-report-total-credit"
          />
          <StatCard
            label="Selisih"
            value={rp(summary?.difference ?? 0)}
            tone={summary?.balanced ? "text-emerald-600" : "text-destructive"}
            hint={summary?.balanced ? "Seimbang" : "Tidak seimbang"}
            testid="journal-report-difference"
          />
        </div>
      )}

      {error && <div className="mb-5"><FinanceError message={error} onRetry={refresh} /></div>}

      {active && !error && (
        <div data-testid="journal-report-results" className="space-y-4">
          {loading ? (
            <div className="rounded-2xl border border-border bg-card px-6 py-12 text-center text-sm text-muted-foreground">
              Memuat jurnal…
            </div>
          ) : entries.length === 0 ? (
            <Empty text="Tidak ada entri jurnal yang cocok dengan filter ini." testid="journal-report-no-results" />
          ) : (
            <>
              {entries.map((entry) => (
                <EntryCard
                  key={entry.entryId}
                  entry={entry}
                  isAdmin={isAdmin}
                  onEdit={openEdit}
                  onDelete={(target) => { setDeleteTarget(target); setDeleteConfirm(""); }}
                />
              ))}
              <div className="flex flex-wrap items-center justify-between gap-2">
                <p className="text-xs text-muted-foreground">
                  Menampilkan {offset + 1}–{offset + entries.length} dari {report?.totalEntries ?? 0} entri
                  (limit {report?.limit ?? JOURNAL_PAGE_SIZE} per halaman).
                </p>
                <div className="flex gap-2">
                  <Button type="button" variant="outline" data-testid="journal-report-prev" disabled={offset <= 0} onClick={() => goToOffset(Math.max(offset - (report?.limit ?? JOURNAL_PAGE_SIZE), 0))}>
                    Sebelumnya
                  </Button>
                  <Button type="button" variant="outline" data-testid="journal-report-next" disabled={!report?.hasMore} onClick={() => goToOffset(offset + (report?.limit ?? JOURNAL_PAGE_SIZE))}>
                    Berikutnya
                  </Button>
                </div>
              </div>
            </>
          )}
        </div>
      )}

      {/* Dialog Edit entri manual */}
      <Dialog open={Boolean(editTarget)} onOpenChange={(open) => { if (!open) setEditTarget(null); }}>
        <DialogContent data-testid="journal-report-edit-dialog" className="safe-dialog max-w-3xl">
          <DialogHeader>
            <DialogTitle>Edit Entri Jurnal Manual</DialogTitle>
            <DialogDescription className="font-mono text-xs">
              ID entri: {editTarget?.entryId}
            </DialogDescription>
          </DialogHeader>
          <form onSubmit={saveEdit} className="space-y-4" data-testid="journal-report-edit-form">
            <div className="grid gap-3 sm:grid-cols-[180px_1fr]">
              <label className="space-y-1.5 text-sm font-medium text-muted-foreground">
                Tanggal entri
                <input
                  data-testid="journal-report-edit-date"
                  type="date" required
                  value={editForm.entryDate}
                  onChange={(e) => setEditForm((c) => ({ ...c, entryDate: e.target.value }))}
                  className="h-11 w-full rounded-lg border border-border bg-background px-3 text-base text-foreground"
                />
              </label>
              <label className="space-y-1.5 text-sm font-medium text-muted-foreground">
                Keterangan
                <input
                  data-testid="journal-report-edit-desc"
                  type="text" required maxLength={240}
                  value={editForm.description}
                  onChange={(e) => setEditForm((c) => ({ ...c, description: e.target.value }))}
                  className="h-11 w-full rounded-lg border border-border bg-background px-3 text-base text-foreground"
                />
              </label>
            </div>

            <div data-testid="journal-report-edit-rows" className="space-y-2">
              {editForm.lines.map((line, index) => (
                <div key={index} className="grid gap-2 rounded-xl border border-border p-3 md:grid-cols-[minmax(150px,1.4fr)_minmax(120px,0.9fr)_minmax(120px,0.9fr)] md:items-end">
                  <label className="space-y-1 text-xs font-medium text-muted-foreground">
                    Akun
                    <select
                      data-testid={`journal-report-edit-account-${index}`}
                      value={line.accountCode}
                      onChange={(e) => updateEditLine(index, "accountCode", e.target.value)}
                      className="h-10 w-full rounded-lg border border-border bg-background px-3 text-sm text-foreground"
                    >
                      <option value="">{line.accountName || "Pilih akun"}</option>
                      {editAccountOptions.map((account) => (
                        <option key={account.account_code} value={account.account_code}>
                          {account.account_name} ({account.account_code})
                        </option>
                      ))}
                    </select>
                  </label>
                  <label className="space-y-1 text-xs font-medium text-muted-foreground">
                    Debit (Rp)
                    <input
                      data-testid={`journal-report-edit-debit-${index}`}
                      type="number" min="0" step="0.01" value={line.debit}
                      onChange={(e) => updateEditLine(index, "debit", e.target.value)}
                      className="h-10 w-full rounded-lg border border-border bg-background px-3 text-right font-mono text-sm text-foreground"
                    />
                  </label>
                  <label className="space-y-1 text-xs font-medium text-muted-foreground">
                    Kredit (Rp)
                    <input
                      data-testid={`journal-report-edit-credit-${index}`}
                      type="number" min="0" step="0.01" value={line.credit}
                      onChange={(e) => updateEditLine(index, "credit", e.target.value)}
                      className="h-10 w-full rounded-lg border border-border bg-background px-3 text-right font-mono text-sm text-foreground"
                    />
                  </label>
                </div>
              ))}
            </div>

            <div className={`grid gap-3 rounded-xl border p-4 sm:grid-cols-3 ${editTotals.balanced ? "border-emerald-500/30 bg-emerald-500/5" : "border-destructive/40 bg-destructive/5"}`}>
              <div>
                <p className="text-xs uppercase tracking-wider text-muted-foreground">Total Debit</p>
                <p className="mt-1 font-mono text-lg font-semibold" data-testid="journal-report-edit-total-debit">{rp(editTotals.debit / 100)}</p>
              </div>
              <div>
                <p className="text-xs uppercase tracking-wider text-muted-foreground">Total Kredit</p>
                <p className="mt-1 font-mono text-lg font-semibold" data-testid="journal-report-edit-total-credit">{rp(editTotals.credit / 100)}</p>
              </div>
              <div>
                <p className="text-xs uppercase tracking-wider text-muted-foreground">Selisih</p>
                <p className={`mt-1 font-mono text-lg font-semibold ${editTotals.balanced ? "text-emerald-700" : "text-destructive"}`} data-testid="journal-report-edit-difference">
                  {rp((editTotals.debit - editTotals.credit) / 100)}
                </p>
              </div>
            </div>

            <DialogFooter>
              <Button type="button" variant="outline" onClick={() => setEditTarget(null)}>Batal</Button>
              <Button type="submit" data-testid="journal-report-edit-save" disabled={savingEdit || !editTotals.balanced}>
                {savingEdit ? "Menyimpan…" : "Simpan Perubahan"}
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>

      {/* Dialog Hapus entri manual (konfirmasi tegas) */}
      <AlertDialog open={Boolean(deleteTarget)} onOpenChange={(open) => { if (!open) { setDeleteTarget(null); setDeleteConfirm(""); } }}>
        <AlertDialogContent data-testid="journal-report-delete-dialog" className="safe-dialog">
          <AlertDialogHeader>
            <AlertDialogTitle>Hapus entri jurnal ini?</AlertDialogTitle>
            <AlertDialogDescription>
              Seluruh baris dalam entri ini akan dihapus agar tidak menyisakan baris yatim / tidak seimbang.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <div className="space-y-2 rounded-xl border border-border bg-secondary/40 p-4 text-sm">
            <div className="flex justify-between gap-4"><span className="text-muted-foreground">ID entri</span><span className="font-mono font-semibold" data-testid="journal-report-delete-entry-id">{deleteTarget?.entryId}</span></div>
            <div className="flex justify-between gap-4"><span className="text-muted-foreground">Tanggal</span><span className="font-mono">{fmtEntryDate(deleteTarget?.entryDate)}</span></div>
            <div className="flex justify-between gap-4"><span className="text-muted-foreground">Keterangan</span><span className="max-w-[60%] text-right">{deleteTarget?.description || "—"}</span></div>
            <div className="flex justify-between gap-4"><span className="text-muted-foreground">Nominal (debit / kredit)</span><span className="font-mono">{rp(deleteTarget?.totalDebit ?? 0)} / {rp(deleteTarget?.totalCredit ?? 0)}</span></div>
          </div>
          <label className="space-y-1.5 text-sm font-medium text-muted-foreground">
            Ketik ID entri untuk konfirmasi
            <input
              data-testid="journal-report-delete-confirm"
              type="text"
              value={deleteConfirm}
              onChange={(e) => setDeleteConfirm(e.target.value)}
              placeholder={deleteTarget?.entryId}
              className="h-11 w-full rounded-lg border border-border bg-background px-3 font-mono text-sm text-foreground"
            />
          </label>
          <AlertDialogFooter>
            <Button type="button" variant="outline" data-testid="journal-report-delete-cancel" onClick={() => { setDeleteTarget(null); setDeleteConfirm(""); }}>
              Batal
            </Button>
            <Button
              type="button"
              data-testid="journal-report-delete-submit"
              disabled={deleting || deleteConfirm.trim() !== (deleteTarget?.entryId || "")}
              onClick={confirmDelete}
              className="bg-destructive text-white hover:bg-destructive/90"
            >
              {deleting ? "Menghapus…" : "Hapus Entri"}
            </Button>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}

function EntryCard({ entry, isAdmin, onEdit, onDelete }) {
  const [expanded, setExpanded] = useState(true);
  const lines = entry.lines.slice(0, MAX_RENDERED_LINES);
  return (
    <div data-testid={`journal-report-entry-${entry.entryId}`} className="overflow-hidden rounded-2xl border border-border bg-card">
      <div className="flex flex-col gap-3 border-b border-border p-4 sm:flex-row sm:items-start sm:justify-between">
        <div className="min-w-0 space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-mono text-xs text-muted-foreground">{entry.entryId}</span>
            <span className={`rounded-full px-2.5 py-0.5 text-xs font-semibold ${entry.isManual ? "bg-sky-100 text-sky-800" : "bg-secondary text-muted-foreground"}`}>
              {sourceTypeLabel(entry.sourceType)}
            </span>
            <span className={`rounded-full px-2.5 py-0.5 text-xs font-semibold ${entry.balanced ? "bg-emerald-100 text-emerald-800" : "bg-red-100 text-red-800"}`}>
              {entry.balanced ? "Seimbang" : "Tidak seimbang"}
            </span>
          </div>
          <p className="truncate font-medium">{entry.description || "—"}</p>
          <p className="text-xs text-muted-foreground">
            {fmtEntryDate(entry.entryDate)} · {entry.lineCount} baris · Debit {rp(entry.totalDebit)} · Kredit {rp(entry.totalCredit)}
          </p>
        </div>
        <div className="flex shrink-0 items-center gap-2">
          <button
            type="button"
            data-testid={`journal-report-entry-${entry.entryId}-toggle`}
            onClick={() => setExpanded((v) => !v)}
            className="h-9 rounded-lg border border-border px-3 text-xs text-muted-foreground hover:bg-secondary"
          >
            {expanded ? "Sembunyikan" : "Lihat baris"}
          </button>
          {isAdmin && entry.isManual && (
            <>
              <button
                type="button"
                data-testid={`journal-report-entry-${entry.entryId}-edit`}
                onClick={() => onEdit(entry)}
                className="inline-flex h-9 items-center gap-1.5 rounded-lg border border-border px-2.5 text-sm text-muted-foreground hover:border-primary hover:text-primary"
              >
                <Pencil className="h-4 w-4" /> Edit
              </button>
              <button
                type="button"
                data-testid={`journal-report-entry-${entry.entryId}-delete`}
                onClick={() => onDelete(entry)}
                className="inline-flex h-9 items-center gap-1.5 rounded-lg px-2.5 text-sm text-muted-foreground hover:bg-destructive/15 hover:text-destructive"
              >
                <Trash2 className="h-4 w-4" /> Hapus
              </button>
            </>
          )}
          {isAdmin && !entry.isManual && (
            <span data-testid={`journal-report-entry-${entry.entryId}-locked`} className="text-xs italic text-muted-foreground">
              Transaksi otomatis — tidak bisa diubah
            </span>
          )}
        </div>
      </div>
      {expanded && (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[560px] text-sm">
            <thead className="bg-secondary/50 text-left text-xs uppercase tracking-wider text-muted-foreground">
              <tr>
                <th className="px-4 py-2 font-semibold">Kode</th>
                <th className="px-4 py-2 font-semibold">Nama Akun</th>
                <th className="px-4 py-2 font-semibold">Jenis</th>
                <th className="px-4 py-2 text-right font-semibold">Debit</th>
                <th className="px-4 py-2 text-right font-semibold">Kredit</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border">
              {lines.map((line, index) => (
                <tr key={`${entry.entryId}-${index}`} data-testid={`journal-report-entry-${entry.entryId}-line-${index}`}>
                  <td className="px-4 py-2 font-mono text-xs">{line.accountCode || "—"}</td>
                  <td className="px-4 py-2">{line.accountName || "—"}</td>
                  <td className="px-4 py-2 text-muted-foreground">{accountTypeLabel(line.accountType)}</td>
                  <td className="px-4 py-2 text-right font-mono tabular-nums">{line.debit > 0 ? rp(line.debit) : "—"}</td>
                  <td className="px-4 py-2 text-right font-mono tabular-nums">{line.credit > 0 ? rp(line.credit) : "—"}</td>
                </tr>
              ))}
            </tbody>
            <tfoot className="bg-secondary/30 font-semibold">
              <tr>
                <td className="px-4 py-2" colSpan={3}>Jumlah</td>
                <td className="px-4 py-2 text-right font-mono tabular-nums">{rp(entry.totalDebit)}</td>
                <td className="px-4 py-2 text-right font-mono tabular-nums">{rp(entry.totalCredit)}</td>
              </tr>
            </tfoot>
          </table>
        </div>
      )}
    </div>
  );
}
