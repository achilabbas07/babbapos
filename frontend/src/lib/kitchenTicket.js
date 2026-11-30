import { itemName } from "./api";

// Item yang belum pernah dikirim ke printer dapur (is_printed masih false).
export const unprintedKitchenItems = (items) =>
  (Array.isArray(items) ? items : []).filter((item) => item && !item.is_printed);

// Kunci dasar sebuah baris keranjang (tanpa ID barisnya), mis. `PRD-1:3`.
const lineBaseKey = (line) => {
  const key = String((line && line.key) || "");
  const index = key.lastIndexOf(":");
  return index > 0 ? key.slice(0, index) : key;
};

// Tambah 1 qty pada baris keranjang.
//
// Penanda per item (`is_printed`) adalah sumber kebenaran status cetak dapur.
// Baris yang SUDAH dicetak tidak boleh diubah qty-nya — kalau diubah, dapur
// sudah memegang qty lama sehingga tambahannya tidak pernah tercetak. Karena
// itu tambahan qty pada baris tercetak dipisah menjadi BARIS BARU yang belum
// dicetak (`is_printed: false`, ID baru), sehingga tiket "TAMBAHAN ORDER"
// hanya memuat selisih qty tersebut. Tambahan berulang digabung ke baris
// selisih yang sama agar tidak menumpuk banyak baris.
export function increaseCartLineQty(lines, key, newLineId) {
  const list = Array.isArray(lines) ? lines : [];
  const line = list.find((item) => item && item.key === key);
  if (!line) return list;
  if (!line.is_printed) {
    return list.map((item) => (item.key === key ? { ...item, qty: item.qty + 1 } : item));
  }
  const base = lineBaseKey(line);
  const sameOwner = (item) => (item.waiterId || null) === (line.waiterId || null)
    && (item.waiterName || "") === (line.waiterName || "");
  const deltaIndex = list.findIndex((item) => item && !item.is_printed
    && lineBaseKey(item) === base && sameOwner(item));
  if (deltaIndex >= 0) {
    return list.map((item, index) => (index === deltaIndex ? { ...item, qty: item.qty + 1 } : item));
  }
  return [
    ...list,
    { ...line, key: `${base}:${newLineId}`, id: newLineId, is_printed: false, qty: 1 },
  ];
}

// Bangun payload tiket dapur untuk printer Bluetooth dari sebuah dokumen
// (open bill atau transaksi). Dipakai agar dapur tetap menerima pesanan pada
// pembayaran langsung (tanpa open bill). Mengembalikan null bila tidak ada
// item baru untuk dicetak, sehingga pemanggil bisa melewati proses cetak.
export function buildKitchenPrintData(source, { isAddOn = false, tableName, time } = {}) {
  if (!source || typeof source !== "object") return null;
  const items = unprintedKitchenItems(source.items_json || source.items);
  if (!items.length) return null;

  const dateText = time || source.orderTime || source.timestamp || source.date;
  return {
    id: source.id,
    isAddOn,
    isDuplicate: false,
    tableName: tableName || source.tableName || source.type || "-",
    orderTime: dateText,
    time: dateText,
    queueNumber: source.queueNumber == null ? null : String(source.queueNumber),
    customerName: source.customerName,
    waiter: source.waiterName || source.userName || "-",
    items: items.map((item) => ({
      ...item,
      name: itemName(item),
      note: item.notes || item.note,
    })),
  };
}
