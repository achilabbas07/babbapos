export function activityRowsForPaidTransaction(rows, trx) {
  const start = Date.parse(trx?.orderTime || "");
  const end = Date.parse(trx?.date || "");
  if (!trx?.tableId || !Number.isFinite(start) || !Number.isFinite(end) || end < start || !Array.isArray(rows)) return [];

  return rows
    .filter((row) => {
      const timestamp = Date.parse(row?.timestamp || "");
      const includesTable = row?.fromTableId === trx.tableId || row?.toTableId === trx.tableId;
      return includesTable && Number.isFinite(timestamp) && timestamp >= start && timestamp <= end;
    })
    .sort((a, b) => Date.parse(a.timestamp) - Date.parse(b.timestamp));
}
