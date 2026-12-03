import { useEffect, useState } from "react";
import { api, errMsg, fmtDate } from "@/lib/api";
import { activityRowsForPaidTransaction } from "@/lib/tableActivityHistory";

const ACTION_LABELS = {
  MOVE_TABLE: "Pindah Meja",
  MERGE_BILL: "Gabung Bill",
};

export function ReceiptActivityHistory({ trx }) {
  const [rows, setRows] = useState([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const transactionId = trx?.id;
  const tableId = trx?.tableId;
  const orderTime = trx?.orderTime;
  const transactionDate = trx?.date;

  useEffect(() => {
    if (!tableId) {
      setRows([]);
      setError(null);
      setLoading(false);
      return undefined;
    }

    const controller = new AbortController();
    setRows([]);
    setError(null);
    setLoading(true);
    api.get("/table-activity-logs", {
      params: { tableId },
      signal: controller.signal,
    }).then(({ data }) => {
      if (!controller.signal.aborted) {
        setRows(activityRowsForPaidTransaction(data, {
          id: transactionId,
          tableId,
          orderTime,
          date: transactionDate,
        }));
      }
    }).catch((requestError) => {
      if (!controller.signal.aborted) setError(requestError);
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false);
    });

    return () => controller.abort();
  }, [transactionId, tableId, orderTime, transactionDate]);

  return (
    <section data-testid="receipt-activity-history" className="no-print rounded-xl border border-border p-3">
      <h3 className="mb-2 text-sm font-semibold">Riwayat Pindah Meja &amp; Gabung Bill</h3>
      <p className="mb-2 text-[11px] text-muted-foreground">Kronologi berdasarkan meja dan waktu transaksi.</p>
      {loading && <p data-testid="receipt-activity-loading" className="text-xs text-muted-foreground">Memuat riwayat...</p>}
      {error && <p data-testid="receipt-activity-error" className="text-xs text-destructive">{errMsg(error)}</p>}
      {!loading && !error && rows.length === 0 && (
        <p data-testid="receipt-activity-empty" className="text-xs text-muted-foreground">Tidak ada riwayat aktivitas untuk transaksi ini.</p>
      )}
      {!error && rows.length > 0 && (
        <ol data-testid="receipt-activity-rows" className="divide-y divide-border">
          {rows.map((row) => (
            <li key={row.id} data-testid={`receipt-activity-${row.id}`} className="space-y-1 py-2 first:pt-0 last:pb-0">
              <div className="flex flex-wrap justify-between gap-2 text-xs">
                <span className="font-semibold">{ACTION_LABELS[row.type] || row.type}</span>
                <time className="text-muted-foreground">{fmtDate(row.timestamp)}</time>
              </div>
              <p className="text-xs">
                {row.fromTableName || row.fromTableId || "-"} <span className="text-muted-foreground">→</span> {row.toTableName || row.toTableId || "-"}
              </p>
              <div className="flex flex-wrap justify-between gap-x-3 text-[11px] text-muted-foreground">
                <span>
                  {row.type === "MERGE_BILL"
                    ? <>Bill sumber: <span className="font-mono">{row.sourceBillId || "-"}</span> → <span className="font-mono">{row.billId || "-"}</span></>
                    : <>Bill: <span className="font-mono">{row.billId || "-"}</span></>}
                </span>
                <span>Staf: {row.userName || "-"}</span>
              </div>
            </li>
          ))}
        </ol>
      )}
    </section>
  );
}
