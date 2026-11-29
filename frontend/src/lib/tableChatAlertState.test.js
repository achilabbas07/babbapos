import {
  countUnreadChats,
  detectNewCustomerChats,
  evaluateChatAlert,
  unreadBySession,
} from "./tableChatAlertState";

const session = (id, unread) => ({ id, unread_count: unread });

describe("countUnreadChats", () => {
  it("menjumlahkan pesan pelanggan yang belum ditangani", () => {
    expect(countUnreadChats([session("s1", 2), session("s2", 3)])).toBe(5);
  });

  it("mengabaikan nilai negatif, null, dan data tidak valid", () => {
    expect(countUnreadChats([session("s1", -4), session("s2", null), null])).toBe(0);
    expect(countUnreadChats(null)).toBe(0);
    expect(countUnreadChats(undefined)).toBe(0);
  });
});

describe("unreadBySession", () => {
  it("memetakan id sesi ke jumlah pesan belum ditangani", () => {
    expect(unreadBySession([session("a", 1), session("b", 0)])).toEqual({ a: 1, b: 0 });
  });

  it("mengembalikan objek kosong untuk masukan tidak valid", () => {
    expect(unreadBySession(null)).toEqual({});
  });
});

describe("detectNewCustomerChats", () => {
  it("hanya mengembalikan sesi yang jumlah unread-nya BERTAMBAH", () => {
    const previous = { a: 1, b: 2, c: 0 };
    const current = { a: 1, b: 3, c: 0 };
    expect(detectNewCustomerChats(previous, current)).toEqual(["b"]);
  });

  it("tidak menganggap sesi baru tanpa pesan pelanggan sebagai chat baru", () => {
    expect(detectNewCustomerChats({}, { baru: 0 })).toEqual([]);
  });

  it("tidak memicu apa pun saat petugas membalas (unread turun ke 0)", () => {
    expect(detectNewCustomerChats({ a: 4 }, { a: 0 })).toEqual([]);
  });

  it("menganggap sesi baru dengan pesan pelanggan sebagai chat baru", () => {
    expect(detectNewCustomerChats({}, { baru: 2 })).toEqual(["baru"]);
  });
});

describe("evaluateChatAlert", () => {
  it("memuat pertama kali (baseline) tidak berbunyi", () => {
    expect(evaluateChatAlert(null, { a: 3 })).toEqual({ alert: false, sessionIds: [], unreadCount: 3 });
  });

  it("berbunyi hanya saat ada pesan pelanggan baru", () => {
    expect(evaluateChatAlert({ a: 1 }, { a: 2 })).toEqual({ alert: true, sessionIds: ["a"], unreadCount: 2 });
  });

  it("tidak berbunyi saat hanya memuat ulang riwayat lama", () => {
    expect(evaluateChatAlert({ a: 2 }, { a: 2 })).toEqual({ alert: false, sessionIds: [], unreadCount: 2 });
  });

  it("tidak berbunyi setelah petugas membalas", () => {
    expect(evaluateChatAlert({ a: 2 }, { a: 0 })).toEqual({ alert: false, sessionIds: [], unreadCount: 0 });
  });
});
