import { activityRowsForPaidTransaction } from "./tableActivityHistory";

describe("activityRowsForPaidTransaction", () => {
  const trx = {
    tableId: "T2",
    orderTime: "2026-12-03T10:00:00+00:00",
    date: "2026-12-03T11:00:00+00:00",
  };

  it("returns matching table activity in chronological order within the paid transaction window", () => {
    const rows = [
      { id: "latest", type: "MERGE_BILL", timestamp: "2026-12-03T10:45:00+00:00", fromTableId: "T3", toTableId: "T2" },
      { id: "before", type: "MOVE_TABLE", timestamp: "2026-12-03T09:59:59+00:00", fromTableId: "T1", toTableId: "T2" },
      { id: "first", type: "MOVE_TABLE", timestamp: "2026-12-03T10:15:00+00:00", fromTableId: "T1", toTableId: "T2" },
      { id: "after", type: "MOVE_TABLE", timestamp: "2026-12-03T11:00:01+00:00", fromTableId: "T1", toTableId: "T2" },
      { id: "other-table", type: "MOVE_TABLE", timestamp: "2026-12-03T10:30:00+00:00", fromTableId: "T4", toTableId: "T5" },
    ];

    expect(activityRowsForPaidTransaction(rows, trx).map((row) => row.id)).toEqual(["first", "latest"]);
  });

  it("returns no activity when the paid transaction has no usable table/time relationship", () => {
    expect(activityRowsForPaidTransaction([{ id: "event" }], { ...trx, orderTime: null })).toEqual([]);
    expect(activityRowsForPaidTransaction([{ id: "event" }], { ...trx, tableId: null })).toEqual([]);
  });
});
