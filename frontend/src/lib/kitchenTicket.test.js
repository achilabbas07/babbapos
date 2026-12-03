import fs from "fs";
import path from "path";
import { buildKitchenPrintData, increaseCartLineQty, unprintedKitchenItems } from "./kitchenTicket";

describe("kitchen ticket auto-print payload", () => {
  it("filters out items that were already sent to the kitchen", () => {
    const items = [
      { id: "a", is_printed: true },
      { id: "b", is_printed: false },
      { id: "c" },
    ];
    expect(unprintedKitchenItems(items).map((item) => item.id)).toEqual(["b", "c"]);
    expect(unprintedKitchenItems(undefined)).toEqual([]);
  });

  it("builds a kitchen payload for a directly-paid transaction (no open bill)", () => {
    const trx = {
      id: "TRX-20261110-0001",
      date: "2026-11-10T02:00:00+08:00",
      type: "Walk In",
      queueNumber: 12,
      userName: "Siti",
      customerName: "Budi",
      items_json: [
        { id: "line-1", productName: "Kopi Susu", qty: 1, notes: "Less sugar", is_printed: false },
        { id: "line-2", productName: "Nasi Goreng", qty: 2, is_printed: false },
      ],
    };

    const ticket = buildKitchenPrintData(trx, { time: "10/11/2026 10:00" });

    expect(ticket).toMatchObject({
      id: "TRX-20261110-0001",
      isAddOn: false,
      isDuplicate: false,
      tableName: "Walk In",
      orderTime: "10/11/2026 10:00",
      time: "10/11/2026 10:00",
      queueNumber: "12",
      customerName: "Budi",
      waiter: "Siti",
    });
    expect(ticket.items.map((item) => item.name)).toEqual(["Kopi Susu", "Nasi Goreng"]);
    expect(ticket.items[0].note).toBe("Less sugar");
  });

  it("prefers the item variant name and flags add-on tickets", () => {
    const bill = {
      id: "BILL-001",
      type: "Dine In",
      items_json: [
        { id: "line-1", productName: "Kopi", variantName: "Kopi Susu", is_printed: true },
        { id: "line-2", productName: "Teh", is_printed: false },
      ],
    };

    const ticket = buildKitchenPrintData(bill, { isAddOn: true, tableName: "A-02" });

    expect(ticket.isAddOn).toBe(true);
    expect(ticket.tableName).toBe("A-02");
    expect(ticket.items).toHaveLength(1);
    expect(ticket.items[0].name).toBe("Teh");
  });

  it("returns null when there is nothing new to print", () => {
    expect(buildKitchenPrintData({ id: "BILL-1", items_json: [] })).toBeNull();
    expect(buildKitchenPrintData({ id: "BILL-1", items_json: [{ id: "a", is_printed: true }] })).toBeNull();
    expect(buildKitchenPrintData(null)).toBeNull();
  });

  it("only prints the newly added items when the server marks old ones printed", () => {
    // Server truth after `update_open_bill`: item lama is_printed true,
    // item baru is_printed false.
    const serverData = {
      id: "BILL-777",
      items_json: [
        { id: "old-1", productName: "Kopi Susu", qty: 1, is_printed: true },
        { id: "new-1", productName: "Nasi Goreng", qty: 2, is_printed: false },
      ],
    };

    const ticket = buildKitchenPrintData(serverData, { isAddOn: true, tableName: "A-02" });

    expect(ticket.isAddOn).toBe(true);
    expect(ticket.items.map((item) => item.name)).toEqual(["Nasi Goreng"]);

    // Tidak ada item baru -> jangan mencetak apa pun.
    const allPrinted = {
      id: "BILL-777",
      items_json: serverData.items_json.map((item) => ({ ...item, is_printed: true })),
    };
    expect(buildKitchenPrintData(allPrinted, { isAddOn: true })).toBeNull();
  });

  it("only prints unprinted add-on items when an existing bill is paid at checkout", () => {
    const paidTransaction = {
      id: "TRX-20261110-0002",
      type: "Dine In",
      items_json: [
        { id: "old-1", productName: "Kopi Susu", qty: 1, is_printed: true },
        { id: "new-1", productName: "Nasi Goreng", qty: 2, is_printed: false },
      ],
    };

    const ticket = buildKitchenPrintData(paidTransaction, { isAddOn: true, tableName: "A-02" });

    expect(ticket.isAddOn).toBe(true);
    expect(ticket.items.map((item) => item.id)).toEqual(["new-1"]);
  });
});

describe("increaseCartLineQty", () => {
  const line = {
    key: "p1:v1:abc",
    id: "abc",
    productId: "p1",
    variantId: "v1",
    productName: "Kopi Susu",
    qty: 2,
    is_printed: false,
    waiterId: "w1",
    waiterName: "Siti",
  };

  it("increments an unprinted line in place", () => {
    const result = increaseCartLineQty([line], "p1:v1:abc", "new-id");
    expect(result).toHaveLength(1);
    expect(result[0].qty).toBe(3);
    expect(result[0].key).toBe("p1:v1:abc");
  });

  it("creates a new unprinted delta line when the line was already printed", () => {
    const printed = { ...line, is_printed: true };
    const result = increaseCartLineQty([printed], "p1:v1:abc", "new-id");

    expect(result).toHaveLength(2);
    // Baris asli tetap utuh (qty lama, masih ditandai tercetak).
    expect(result[0]).toMatchObject({ id: "abc", qty: 2, is_printed: true });
    // Baris selisih baru siap dicetak ke dapur.
    expect(result[1]).toMatchObject({
      id: "new-id",
      key: "p1:v1:new-id",
      qty: 1,
      is_printed: false,
      productId: "p1",
      variantId: "v1",
      waiterId: "w1",
    });
  });

  it("merges repeated increments into the existing delta line", () => {
    const printed = { ...line, is_printed: true };
    const once = increaseCartLineQty([printed], "p1:v1:abc", "new-id");
    const twice = increaseCartLineQty(once, "p1:v1:abc", "other-id");

    expect(twice).toHaveLength(2);
    expect(twice[1]).toMatchObject({ id: "new-id", qty: 2, is_printed: false });
    expect(twice[0]).toMatchObject({ id: "abc", qty: 2, is_printed: true });
  });

  it("does not merge delta lines that belong to a different waiter", () => {
    const printed = { ...line, is_printed: true };
    const delta = { ...line, key: "p1:v1:abc:new-id", id: "new-id", qty: 1, is_printed: false, waiterId: "w2", waiterName: "Budi" };
    const result = increaseCartLineQty([printed, delta], "p1:v1:abc", "another-id");

    expect(result).toHaveLength(3);
    expect(result[2]).toMatchObject({ id: "another-id", qty: 1, is_printed: false });
  });

  it("is a no-op for unknown keys and non-array input", () => {
    expect(increaseCartLineQty([line], "missing", "x")).toEqual([line]);
    expect(increaseCartLineQty(null, "p1:v1:abc", "x")).toEqual([]);
  });
});

describe("kitchen print source guards", () => {
  const readSource = (...segments) =>
    fs.readFileSync(path.join(__dirname, "..", ...segments), "utf8");

  it("keeps POS.jsx forwarding server print markers instead of resetting them", () => {
    const pos = readSource("pages", "POS.jsx");

    // Regresi: jangan lagi memaksa is_printed:false sebelum auto-print.
    expect(pos).not.toMatch(/is_printed:\s*false,\s*key:\s*cartItemKey/);
    // Auto-print memakai data server apa adanya.
    expect(pos).toMatch(/autoPrintKitchenTicket\(data,\s*\{/);
    // Qty yang ditambah pada baris tercetak menjadi baris selisih baru.
    expect(pos).toMatch(/increaseCartLineQty\(c,\s*id,\s*createItemId\(\)\)/);
  });

  it("auto-prints unprinted items on checkout whether or not an open bill exists", () => {
    const pos = readSource("pages", "POS.jsx");

    expect(pos).toMatch(/await autoPrintKitchenTicket\(data,\s*\{[\s\S]*?persistPrintStatus:\s*false/);
    expect(pos).not.toMatch(/if\s*\(!order\.billId\)\s*\{\s*await autoPrintKitchenTicket/);
  });

  it("keeps manual reprint as DUPLIKAT without touching the transaction record", () => {
    const dialog = readSource("components", "tables", "PrintTicketDialog.jsx");

    expect(dialog).toMatch(/isDuplicate:\s*reprint/);
    expect(dialog).toMatch(/reprint\s*\?\s*printedItems\s*:\s*unprintedItems/);
    // Cabang cetak ulang berhenti lebih awal tanpa memanggil RPC penanda tercetak.
    expect(dialog).toMatch(/if \(reprint\) \{\s*incrementPrintCount\(printKey\);\s*return;\s*\}/);
  });

  it("keeps the kitchen reprint behind the admin PIN gate", () => {
    const detail = readSource("components", "tables", "TableDetailDialog.jsx");

    expect(detail).toMatch(/\/auth\/verify-admin/);
    expect(detail).toMatch(/kitchen-pin/);
  });
});
