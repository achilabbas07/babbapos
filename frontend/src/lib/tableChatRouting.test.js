// Uji kontrak ROUTING fitur Chat Meja (QR) langsung dari sumber App.js.
//
// Tujuan: memastikan dua hal yang mudah rusak saat refactor tetap benar:
//  1. Halaman pelanggan `/t/:token` didaftarkan PUBLIK — di LUAR pembungkus
//     `<Protected><Layout /></Protected>` supaya pelanggan tidak perlu login.
//  2. Menu operasional `/chat` punya halaman di `PAGES` (kalau tidak, rute
//     ter-generate tanpa komponen dan menu jadi kosong).
import fs from "fs";
import path from "path";

const APP_SOURCE = fs.readFileSync(path.join(__dirname, "..", "App.js"), "utf8");
const NAV_SOURCE = fs.readFileSync(path.join(__dirname, "nav.js"), "utf8");
const STAFF_PAGE_SOURCE = fs.readFileSync(path.join(__dirname, "..", "pages", "TableChat.jsx"), "utf8");

describe("routing Chat Meja", () => {
  it("mendaftarkan halaman pelanggan /t/:token di luar Layout/Protected", () => {
    const routeIndex = APP_SOURCE.indexOf('path="/t/:token"');
    const guardIndex = APP_SOURCE.indexOf("<Route element={<Protected><Layout /></Protected>}>");
    expect(routeIndex).toBeGreaterThan(-1);
    expect(guardIndex).toBeGreaterThan(-1);
    // Rute publik harus muncul SEBELUM pembungkus Protected/Layout.
    expect(routeIndex).toBeLessThan(guardIndex);
    expect(APP_SOURCE).toContain("<TableChatPublic />");
  });

  it("mendaftarkan halaman operasional /chat pada PAGES", () => {
    expect(APP_SOURCE).toMatch(/"\/chat":\s*TableChat\b/);
    expect(APP_SOURCE).toContain('import TableChat from "@/pages/TableChat"');
  });

  it("mendaftarkan menu Chat Meja untuk semua peran operasional", () => {
    expect(NAV_SOURCE).toMatch(/to:\s*"\/chat",\s*label:\s*"Chat Meja"/);
  });
});

describe("jawaban cepat petugas di panel Chat Meja", () => {
  it("memakai daftar STAFF_QUICK_REPLIES dari lib", () => {
    expect(STAFF_PAGE_SOURCE).toContain("STAFF_QUICK_REPLIES");
    expect(STAFF_PAGE_SOURCE).toMatch(/from\s+"@\/lib\/tableChat"/);
  });

  it("menampilkan tombol jawaban cepat sekali klik di panel balasan", () => {
    expect(STAFF_PAGE_SOURCE).toContain('data-testid="chat-quick-replies"');
    expect(STAFF_PAGE_SOURCE).toContain('data-testid="chat-quick-reply"');
    // Tombol mengirim teks preset langsung (kirim sekali klik).
    expect(STAFF_PAGE_SOURCE).toMatch(/onClick=\{\(\)\s*=>\s*send\(text\)\}/);
  });
});
