import { useEffect, useState } from "react";
import { History } from "lucide-react";
import { api, errMsg, fmtDate } from "@/lib/api";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";

const ACTION_LABELS = {
  MOVE_TABLE: "Pindah Meja",
  MERGE_BILL: "Gabung Bill",
};

export function TableActivityHistoryDialog({ table, open, onClose }) {
  const [rows, setRows] = useState([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);

  useEffect(() => {
    if (!open || !table?.id) return undefined;
    const controller = new AbortController();
    setRows([]);
    setError(null);
    setLoading(true);
    api.get("/table-activity-logs", {
      params: { tableId: table.id },
      signal: controller.signal,
    }).then(({ data }) => {
      if (!controller.signal.aborted) setRows(Array.isArray(data) ? data : []);
    }).catch((e) => {
      if (!controller.signal.aborted) setError(e);
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false);
    });
    return () => controller.abort();
  }, [open, table?.id]);

  return (
    <Dialog open={open} onOpenChange={(value) => !value && onClose()}>
      <DialogContent data-testid="table-activity-history-dialog" className="max-h-[85dvh] overflow-y-auto sm:max-w-xl">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <History className="h-5 w-5 text-primary" />
            Riwayat Aktivitas Meja {table?.name}
          </DialogTitle>
        </DialogHeader>

        {loading && <p data-testid="table-activity-loading" className="py-6 text-center text-sm text-muted-foreground">Memuat riwayat...</p>}
        {error && <p data-testid="table-activity-error" className="py-4 text-sm text-destructive">Riwayat aktivitas gagal dimuat: {errMsg(error)}</p>}
        {!loading && !error && rows.length === 0 && (
          <p data-testid="table-activity-empty" className="py-6 text-center text-sm text-muted-foreground">Belum ada aktivitas pindah meja atau gabung bill.</p>
        )}

        {rows.length > 0 && (
          <ol data-testid="table-activity-rows" className="divide-y divide-border rounded-xl border border-border">
            {rows.map((row) => (
              <li key={row.id} data-testid={`table-activity-${row.type}-${row.id}`} className="space-y-2 px-4 py-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="text-sm font-semibold">{ACTION_LABELS[row.type] || row.type}</span>
                  <time className="text-xs text-muted-foreground">{fmtDate(row.timestamp)}</time>
                </div>
                <p className="text-sm">
                  {row.fromTableName || row.fromTableId || "-"} <span className="text-muted-foreground">→</span> {row.toTableName || row.toTableId || "-"}
                </p>
                <div className="flex flex-wrap justify-between gap-x-3 gap-y-1 text-xs text-muted-foreground">
                  <span>Bill: <span className="font-mono">{row.type === "MERGE_BILL" ? `${row.sourceBillId} → ${row.billId}` : row.billId}</span></span>
                  <span>Oleh: {row.userName || "-"}</span>
                </div>
              </li>
            ))}
          </ol>
        )}
      </DialogContent>
    </Dialog>
  );
}
