import { useCallback, useEffect, useMemo, useState } from "react";
import { AlertTriangle, CheckCircle2, Lock, RotateCw, ShieldCheck } from "lucide-react";
import { toast } from "sonner";
import { api, errMsg, rp } from "@/lib/api";
import { useAuth } from "@/context/AuthContext";
import { isAdminRole } from "@/lib/openBillDisplay";
import { PageHeader } from "@/components/PageHeader";
import { Button } from "@/components/ui/button";
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { FinanceError, LoadingPanel, Money } from "./FinanceShared";
import {
  MONTH_OPTIONS,
  PERIOD_STATUS_CLOSED,
  buildPeriodMonth,
  canAttemptClose,
  confirmSummary,
  describeReadiness,
  formatPeriodLabel,
  normalizePeriods,
  normalizeReadiness,
  normalizeSnapshots,
  periodStatusLabel,
  periodStatusTone,
  snapshotTotals,
  validateCloseNotes,
} from "@/lib/closingBookData";

const thisMonthPeriod = () => {
  const now = new Date();
  return buildPeriodMonth(now.getFullYear(), `${now.getMonth() + 1}`.padStart(2, "0"));
};

const fmtWhen = (iso) => {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return `${iso}`;
  return d.toLocaleString("id-ID", { dateStyle: "medium", timeStyle: "short" });
};

export default function ClosingBook() {
  const { user } = useAuth();
  const isAdmin = isAdminRole(user);

  const [periods, setPeriods] = useState([]);
  const [loadingPeriods, setLoadingPeriods] = useState(false);
  const [periodsError, setPeriodsError] = useState("");

  const [selected, setSelected] = useState(thisMonthPeriod());
  const [readiness, setReadiness] = useState(null);
  const [checking, setChecking] = useState(false);
  const [checkError, setCheckError] = useState("");

  const [snapshots, setSnapshots] = useState({ periodMonth: "", accountCount: 0, snapshots: [] });
  const [loadingSnapshots, setLoadingSnapshots] = useState(false);

  const [confirmOpen, setConfirmOpen] = useState(false);
  const [closeNotes, setCloseNotes] = useState("");
  const [closing, setClosing] = useState(false);

  const loadPeriods = useCallback(async () => {
    if (!isAdmin) return;
    setPeriodsError("");
    setLoadingPeriods(true);
    try {
      const { data } = await api.get("/finance/accounting-periods");
      setPeriods(normalizePeriods(data));
    } catch (error) {
      setPeriodsError(errMsg(error));
    } finally {
      setLoadingPeriods(false);
    }
  }, [isAdmin]);

  const loadSnapshots = useCallback(async (periodMonth) => {
    if (!isAdmin || !periodMonth) return;
    setLoadingSnapshots(true);
    try {
      const { data } = await api.get(`/finance/accounting-periods/${periodMonth}/snapshots`);
      setSnapshots(normalizeSnapshots(data));
    } catch (error) {
      toast.error(errMsg(error));
      setSnapshots({ periodMonth, accountCount: 0, snapshots: [] });
    } finally {
      setLoadingSnapshots(false);
    }
  }, [isAdmin]);

  useEffect(() => { loadPeriods(); }, [loadPeriods]);

  useEffect(() => {
    // Snapshot hanya ditampilkan untuk periode yang sudah ditutup.
    const row = periods.find((item) => item.periodMonth === selected);
    if (row && row.status === PERIOD_STATUS_CLOSED) {
      loadSnapshots(selected);
    } else {
      setSnapshots({ periodMonth: selected, accountCount: 0, snapshots: [] });
    }
  }, [periods, selected, loadSnapshots]);

  const selectedPeriod = useMemo(
    () => periods.find((item) => item.periodMonth === selected) || null,
    [periods, selected],
  );

  const checkReadiness = useCallback(async (periodMonth) => {
    if (!isAdmin || !periodMonth) return;
    setCheckError("");
    setChecking(true);
    try {
      const { data } = await api.get(`/finance/accounting-periods/${periodMonth}/readiness`);
      setReadiness(normalizeReadiness(data));
    } catch (error) {
      setCheckError(errMsg(error));
      setReadiness(null);
    } finally {
      setChecking(false);
    }
  }, [isAdmin]);

  const openConfirm = () => {
    const notesCheck = validateCloseNotes(closeNotes);
    if (!notesCheck.ok) {
      toast.error(notesCheck.error);
      return;
    }
    setConfirmOpen(true);
  };

  const runClose = async () => {
    const notesCheck = validateCloseNotes(closeNotes);
    if (!notesCheck.ok) {
      toast.error(notesCheck.error);
      return;
    }
    setClosing(true);
    try {
      const { data } = await api.post(`/finance/accounting-periods/${selected}/close`, {
        notes: notesCheck.value,
      });
      toast.success(data?.message || `Periode ${formatPeriodLabel(selected)} berhasil ditutup.`);
      setConfirmOpen(false);
      setCloseNotes("");
      setReadiness(null);
      await loadPeriods();
      await loadSnapshots(selected);
    } catch (error) {
      toast.error(errMsg(error));
    } finally {
      setClosing(false);
    }
  };

  const readinessInfo = useMemo(() => describeReadiness(readiness), [readiness]);
  const totals = useMemo(() => snapshotTotals(snapshots.snapshots), [snapshots]);
  const closeEnabled = canAttemptClose(selectedPeriod, readiness);

  // Guard halaman (defense-in-depth): non-admin tidak pernah melihat data.
  if (!isAdmin) {
    return (
      <div>
        <PageHeader title="Tutup Buku" subtitle="Kunci periode akuntansi bulanan (khusus admin)." />
        <div data-testid="closing-book-notice" className="rounded-2xl border border-destructive/40 bg-destructive/5 p-6 text-sm text-destructive">
          Halaman ini hanya dapat diakses oleh admin.
        </div>
      </div>
    );
  }

  return (
    <div>
      <PageHeader
        title="Tutup Buku"
        subtitle="Kunci periode akuntansi bulanan dan simpan snapshot saldo akun untuk audit."
      >
        <button
          type="button"
          data-testid="closing-book-refresh"
          onClick={loadPeriods}
          className="inline-flex h-10 items-center gap-2 rounded-lg border border-border px-3 text-sm text-muted-foreground hover:bg-secondary"
        >
          <RotateCw className={`h-4 w-4 ${loadingPeriods ? "animate-spin" : ""}`} /> Muat ulang
        </button>
      </PageHeader>

      {/* Panel pemilihan periode + pengecekan kesiapan */}
      <div data-testid="closing-book-period-panel" className="mb-5 rounded-2xl border border-border bg-card p-4">
        <div className="flex flex-wrap items-end gap-3">
          <label className="flex flex-col gap-1.5 text-sm font-medium text-muted-foreground">
            Tahun
            <input
              data-testid="closing-book-year"
              type="number" min="2000" max="2100"
              value={Number(selected.slice(0, 4))}
              onChange={(e) => {
                const next = buildPeriodMonth(e.target.value, selected.slice(5, 7));
                if (next) setSelected(next);
              }}
              className="h-11 w-28 rounded-lg border border-border bg-background px-3 text-base text-foreground"
            />
          </label>
          <label className="flex flex-col gap-1.5 text-sm font-medium text-muted-foreground">
            Bulan
            <select
              data-testid="closing-book-month"
              value={selected.slice(5, 7)}
              onChange={(e) => {
                const next = buildPeriodMonth(selected.slice(0, 4), e.target.value);
                if (next) setSelected(next);
              }}
              className="h-11 w-40 rounded-lg border border-border bg-background px-3 text-base text-foreground"
            >
              {MONTH_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>{option.label}</option>
              ))}
            </select>
          </label>
          <Button
            type="button"
            data-testid="closing-book-check"
            onClick={() => checkReadiness(selected)}
            disabled={checking}
            className="h-11"
          >
            <ShieldCheck className="mr-1 h-4 w-4" />
            {checking ? "Memeriksa…" : "Cek Kesiapan"}
          </Button>
          <Button
            type="button"
            data-testid="closing-book-close-button"
            onClick={openConfirm}
            disabled={!closeEnabled || closing}
            className="h-11"
          >
            <Lock className="mr-1 h-4 w-4" /> Tutup Buku
          </Button>
        </div>
        <p className="mt-2 text-xs text-muted-foreground">
          Periode terpilih: <span className="font-semibold text-foreground">{formatPeriodLabel(selected)}</span>
          {selectedPeriod && <> · status saat ini: <span className="font-semibold text-foreground">{periodStatusLabel(selectedPeriod.status)}</span></>}
        </p>
      </div>

      {checkError && <div className="mb-5"><FinanceError message={checkError} onRetry={() => checkReadiness(selected)} /></div>}

      {/* Hasil pengecekan kesiapan */}
      {readiness && (
        <div
          data-testid="closing-book-readiness"
          className={`mb-5 rounded-2xl border p-4 ${readinessInfo.ok ? "border-emerald-500/40 bg-emerald-500/5" : "border-amber-500/40 bg-amber-500/5"}`}
        >
          <div className="flex items-start gap-2">
            {readinessInfo.ok
              ? <CheckCircle2 className="mt-0.5 h-5 w-5 shrink-0 text-emerald-600" />
              : <AlertTriangle className="mt-0.5 h-5 w-5 shrink-0 text-amber-600" />}
            <div className="space-y-1">
              <p
                data-testid="closing-book-readiness-message"
                className={`text-sm font-semibold ${readinessInfo.ok ? "text-emerald-700" : "text-amber-700"}`}
              >
                {readinessInfo.headline}
              </p>
              {readinessInfo.details.length > 0 && (
                <ul className="ml-4 list-disc space-y-0.5 text-xs text-muted-foreground">
                  {readinessInfo.details.map((detail) => <li key={detail}>{detail}</li>)}
                </ul>
              )}
              <div className="flex flex-wrap gap-4 pt-1 text-xs text-muted-foreground">
                <span data-testid="closing-book-openbill-count">Open bill: <span className="font-mono">{readiness.openbillCount}</span></span>
                <span data-testid="closing-book-unbalanced-count">Entri tidak seimbang: <span className="font-mono">{readiness.unbalancedEntryCount}</span></span>
                {readiness.blockingPeriod && (
                  <span data-testid="closing-book-blocking-period">Periode penghambat: <span className="font-mono">{formatPeriodLabel(readiness.blockingPeriod)}</span></span>
                )}
              </div>
            </div>
          </div>
        </div>
      )}

      {/* Daftar periode */}
      <div className="mb-6 rounded-2xl border border-border bg-card">
        <div className="border-b border-border p-4">
          <h2 className="text-xs font-semibold uppercase tracking-[0.2em] text-muted-foreground">Daftar Periode</h2>
        </div>
        {periodsError && <div className="p-4"><FinanceError message={periodsError} onRetry={loadPeriods} /></div>}
        {loadingPeriods && periods.length === 0 ? (
          <LoadingPanel />
        ) : periods.length === 0 ? (
          <div data-testid="closing-book-periods-empty" className="px-6 py-12 text-center text-sm text-muted-foreground">
            Belum ada periode akuntansi tersimpan.
          </div>
        ) : (
          <div data-testid="closing-book-periods-table" className="overflow-x-auto">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Periode</TableHead>
                  <TableHead>Status</TableHead>
                  <TableHead>Ditutup Pada</TableHead>
                  <TableHead>Ditutup Oleh</TableHead>
                  <TableHead className="text-right">Akun Snapshot</TableHead>
                  <TableHead>Catatan</TableHead>
                  <TableHead>Aksi</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {periods.map((period) => (
                  <TableRow
                    key={period.periodMonth}
                    data-testid={`closing-book-period-row-${period.periodMonth}`}
                    className={period.periodMonth === selected ? "bg-secondary/40" : ""}
                  >
                    <TableCell className="font-semibold" data-testid={`closing-book-period-month-${period.periodMonth}`}>
                      {formatPeriodLabel(period.periodMonth)}
                    </TableCell>
                    <TableCell>
                      <span
                        data-testid={`closing-book-period-status-${period.periodMonth}`}
                        className={`rounded-full px-2.5 py-0.5 text-xs font-semibold ${periodStatusTone(period.status)}`}
                      >
                        {periodStatusLabel(period.status)}
                      </span>
                    </TableCell>
                    <TableCell className="whitespace-nowrap text-muted-foreground">{fmtWhen(period.closedAt)}</TableCell>
                    <TableCell className="font-mono text-muted-foreground">{period.closedBy || "—"}</TableCell>
                    <TableCell className="text-right font-mono">{period.snapshotAccountCount}</TableCell>
                    <TableCell className="max-w-[16rem] truncate text-muted-foreground" title={period.notes || ""}>{period.notes || "—"}</TableCell>
                    <TableCell>
                      <button
                        type="button"
                        data-testid={`closing-book-period-select-${period.periodMonth}`}
                        onClick={() => setSelected(period.periodMonth)}
                        className="rounded-lg border border-border px-3 py-1.5 text-xs text-muted-foreground hover:border-primary hover:text-primary"
                      >
                        Pilih
                      </button>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
        )}
      </div>

      {/* Ringkasan snapshot akun untuk periode terpilih */}
      <div className="rounded-2xl border border-border bg-card">
        <div className="flex flex-col gap-3 border-b border-border p-4 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <h2 className="text-xs font-semibold uppercase tracking-[0.2em] text-muted-foreground">Ringkasan Snapshot Akun</h2>
            <p className="mt-1 text-xs text-muted-foreground">
              Periode {formatPeriodLabel(selected)} · {snapshots.accountCount} akun
            </p>
          </div>
          {selectedPeriod?.status === PERIOD_STATUS_CLOSED && (
            <button
              type="button"
              data-testid="closing-book-snapshots-refresh"
              onClick={() => loadSnapshots(selected)}
              className="inline-flex h-9 items-center gap-2 rounded-lg border border-border px-3 text-xs text-muted-foreground hover:bg-secondary"
            >
              <RotateCw className={`h-4 w-4 ${loadingSnapshots ? "animate-spin" : ""}`} /> Muat ulang snapshot
            </button>
          )}
        </div>

        {selectedPeriod?.status !== PERIOD_STATUS_CLOSED ? (
          <div data-testid="closing-book-snapshots-empty" className="px-6 py-12 text-center text-sm text-muted-foreground">
            Snapshot akun tersedia setelah periode ditutup.
          </div>
        ) : loadingSnapshots && snapshots.snapshots.length === 0 ? (
          <LoadingPanel />
        ) : snapshots.snapshots.length === 0 ? (
          <div data-testid="closing-book-snapshots-empty" className="px-6 py-12 text-center text-sm text-muted-foreground">
            Tidak ada snapshot akun untuk periode ini.
          </div>
        ) : (
          <div data-testid="closing-book-snapshots-table" className="overflow-x-auto">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Kode</TableHead>
                  <TableHead>Nama Akun</TableHead>
                  <TableHead>Jenis</TableHead>
                  <TableHead className="text-right">Saldo Awal (D)</TableHead>
                  <TableHead className="text-right">Saldo Awal (K)</TableHead>
                  <TableHead className="text-right">Mutasi (D)</TableHead>
                  <TableHead className="text-right">Mutasi (K)</TableHead>
                  <TableHead className="text-right">Saldo Akhir (D)</TableHead>
                  <TableHead className="text-right">Saldo Akhir (K)</TableHead>
                  <TableHead className="text-right">Saldo Neto</TableHead>
                  <TableHead className="text-right">Entri</TableHead>
                  <TableHead className="text-right">Baris</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {snapshots.snapshots.map((row, index) => (
                  <TableRow key={`${row.accountCode || "unmapped"}-${index}`} data-testid={`closing-book-snapshot-row-${index + 1}`}>
                    <TableCell className="font-mono text-xs">{row.accountCode || "—"}</TableCell>
                    <TableCell className="font-medium">{row.accountName || "—"}</TableCell>
                    <TableCell className="text-muted-foreground">{row.accountType || "—"}</TableCell>
                    <TableCell className="text-right font-mono tabular-nums">{rp(row.openingDebit)}</TableCell>
                    <TableCell className="text-right font-mono tabular-nums">{rp(row.openingCredit)}</TableCell>
                    <TableCell className="text-right font-mono tabular-nums">{rp(row.periodDebit)}</TableCell>
                    <TableCell className="text-right font-mono tabular-nums">{rp(row.periodCredit)}</TableCell>
                    <TableCell className="text-right font-mono tabular-nums">{rp(row.closingDebit)}</TableCell>
                    <TableCell className="text-right font-mono tabular-nums">{rp(row.closingCredit)}</TableCell>
                    <TableCell className={`text-right font-mono tabular-nums ${row.netBalance < 0 ? "text-destructive" : ""}`}>{rp(row.netBalance)}</TableCell>
                    <TableCell className="text-right font-mono">{row.entryCount}</TableCell>
                    <TableCell className="text-right font-mono">{row.rowCount}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
              <tfoot className="bg-secondary/30 font-semibold">
                <TableRow data-testid="closing-book-snapshot-totals">
                  <TableCell colSpan={3}>Jumlah</TableCell>
                  <TableCell className="text-right font-mono tabular-nums">{rp(totals.openingDebit)}</TableCell>
                  <TableCell className="text-right font-mono tabular-nums">{rp(totals.openingCredit)}</TableCell>
                  <TableCell className="text-right font-mono tabular-nums">{rp(totals.periodDebit)}</TableCell>
                  <TableCell className="text-right font-mono tabular-nums">{rp(totals.periodCredit)}</TableCell>
                  <TableCell className="text-right font-mono tabular-nums">{rp(totals.closingDebit)}</TableCell>
                  <TableCell className="text-right font-mono tabular-nums">{rp(totals.closingCredit)}</TableCell>
                  <TableCell className="text-right font-mono tabular-nums"><Money value={totals.netBalance} /></TableCell>
                  <TableCell className="text-right font-mono">{totals.entryCount}</TableCell>
                  <TableCell className="text-right font-mono">{totals.rowCount}</TableCell>
                </TableRow>
              </tfoot>
            </Table>
          </div>
        )}
      </div>

      {/* Modal konfirmasi tutup buku */}
      <Dialog open={confirmOpen} onOpenChange={(open) => { if (!closing) setConfirmOpen(open); }}>
        <DialogContent data-testid="closing-book-confirm-dialog" className="safe-dialog max-w-md">
          <DialogHeader>
            <DialogTitle>Konfirmasi Tutup Buku</DialogTitle>
            <DialogDescription>
              Setelah ditutup, jurnal untuk periode ini tidak dapat diubah lagi. Tindakan ini
              menyimpan snapshot saldo akun dan mengunci periode.
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-2 rounded-xl border border-border bg-secondary/40 p-4 text-sm">
            {confirmSummary(selectedPeriod).map((item) => (
              <div key={item.key} className="flex justify-between gap-4">
                <span className="text-muted-foreground">{item.label}</span>
                <span className="font-semibold">{item.value}</span>
              </div>
            ))}
          </div>
          <label className="space-y-1.5 text-sm font-medium text-muted-foreground">
            Catatan (opsional)
            <textarea
              data-testid="closing-book-notes"
              rows={3}
              maxLength={500}
              value={closeNotes}
              onChange={(e) => setCloseNotes(e.target.value)}
              placeholder="Contoh: Tutup buku November 2026, sudah direkonsiliasi."
              className="w-full rounded-lg border border-border bg-background px-3 py-2 text-base text-foreground"
            />
          </label>
          <DialogFooter>
            <Button type="button" variant="outline" data-testid="closing-book-cancel" onClick={() => setConfirmOpen(false)} disabled={closing}>
              Batal
            </Button>
            <Button
              type="button"
              data-testid="closing-book-confirm"
              onClick={runClose}
              disabled={closing}
              className="bg-destructive text-white hover:bg-destructive/90"
            >
              {closing ? "Menutup…" : "Ya, Tutup Buku"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
