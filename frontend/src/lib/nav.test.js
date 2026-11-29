import {
  FINANCE_NAV,
  NAV,
  NAV_GROUPS,
  OPERATIONAL_NAV,
  OPERATIONAL_REPORTS_GROUP_ID,
  OPERATIONAL_REPORTS_NAV_GROUP,
  OWNER_MODE_ALLOWED_PATHS,
  OWNER_MODE_GROUPS,
  OWNER_NAV,
  filterNavItemsByRole,
  filterOwnerModeGroups,
} from "./nav";

const ALL_ROUTES = [...NAV, ...FINANCE_NAV, ...OPERATIONAL_NAV, ...OWNER_NAV];

describe("navigasi sidebar bertingkat", () => {
  it("menyusun sub-menu 'Laporan & Analisa Operasional' sesuai urutan yang diminta", () => {
    expect(OPERATIONAL_REPORTS_NAV_GROUP.id).toBe(OPERATIONAL_REPORTS_GROUP_ID);
    expect(OPERATIONAL_REPORTS_NAV_GROUP.items.map((n) => n.to)).toEqual([
      "/reports/product-sales",
      "/reports/void-sales",
      "/reports/waiter-sales-target",
      "/reports/point-reward",
      "/reports/customer-behavior",
      "/reports/promo",
      "/transactions",
      "/shifts",
    ]);
    expect(OPERATIONAL_REPORTS_NAV_GROUP.items.map((n) => n.label)).toEqual([
      "Laporan Penjualan Produk",
      "Laporan Void",
      "Laporan Sales Target",
      "Laporan Point Reward",
      "Analisa Perilaku Pelanggan",
      "Laporan Promo",
      "Transaksi",
      "Riwayat Shift",
    ]);
  });

  it("mendaftarkan 'Laporan Promo' sebagai menu ADMIN-only di grup operasional", () => {
    const promo = OPERATIONAL_NAV.find((item) => item.to === "/reports/promo");
    expect(promo).toMatchObject({
      label: "Laporan Promo",
      roles: ["admin"],
      group: OPERATIONAL_REPORTS_GROUP_ID,
    });
    // Muncul untuk admin, tersembunyi untuk kasir/waiter.
    expect(filterNavItemsByRole([OPERATIONAL_REPORTS_NAV_GROUP], "admin")[0].items.map((n) => n.to)).toContain(
      "/reports/promo",
    );
    expect(filterNavItemsByRole([OPERATIONAL_REPORTS_NAV_GROUP], "kasir")).toHaveLength(0);
  });

  it("memindahkan Transaksi & Riwayat Shift ke dalam grup operasional, bukan di luar", () => {
    const operational = NAV_GROUPS.find((group) => group.id === "operasional");
    const operationalPaths = operational.items.map((item) => item.to);
    expect(operationalPaths).toEqual(["/pos", "/tables", "/open-bills", "/targets", "/cash", "/customers", "/chat"]);

    const management = NAV_GROUPS.find((group) => group.id === "manajemen");
    const topLevelPaths = management.items.filter((item) => !item.items).map((item) => item.to);
    expect(topLevelPaths).not.toContain("/transactions");
    expect(topLevelPaths).not.toContain("/shifts");
    // Sub-menu "Point Reward" berada tepat setelah "Promo" di grup manajemen.
    expect(topLevelPaths.indexOf("/point-reward-settings")).toBe(topLevelPaths.indexOf("/promos") + 1);
    // Grup nested-nya menjadi anak pertama di grup manajemen.
    expect(management.items[0]).toBe(OPERATIONAL_REPORTS_NAV_GROUP);
  });

  it("tetap mendaftarkan Transaksi & Riwayat Shift untuk pembuatan route (peran admin)", () => {
    const byPath = Object.fromEntries(ALL_ROUTES.map((item) => [item.to, item]));
    expect(byPath["/transactions"]).toMatchObject({ label: "Transaksi", roles: ["admin"] });
    expect(byPath["/shifts"]).toMatchObject({ label: "Riwayat Shift", roles: ["admin"] });
    // Menu khusus "Chat Meja" (QR) tersedia untuk semua peran operasional.
    expect(byPath["/chat"]).toMatchObject({ label: "Chat Meja", roles: ["admin", "kasir", "waiter"] });
    // Setiap item menu yang tampil di sidebar punya route-nya (tidak ada menu yatim).
    const sidebarPaths = NAV_GROUPS.flatMap((group) =>
      group.items.flatMap((item) => (item.items ? item.items.map((n) => n.to) : [item.to])),
    );
    for (const path of sidebarPaths) {
      expect(byPath[path]).toBeDefined();
    }
  });

  it("tidak menghasilkan route duplikat setelah penataan ulang", () => {
    const paths = ALL_ROUTES.map((item) => item.to);
    expect(new Set(paths).size).toBe(paths.length);
  });

  it("menyaring sub-menu menyesuaikan peran tanpa menyisakan grup kosong", () => {
    const adminNested = filterNavItemsByRole([OPERATIONAL_REPORTS_NAV_GROUP], "admin");
    expect(adminNested).toHaveLength(1);
    expect(adminNested[0].items).toHaveLength(8);

    // Kasir/waiter bukan admin: grup operasional habis difilter -> tidak dirender.
    expect(filterNavItemsByRole([OPERATIONAL_REPORTS_NAV_GROUP], "kasir")).toHaveLength(0);
    expect(filterNavItemsByRole([OPERATIONAL_REPORTS_NAV_GROUP], "waiter")).toHaveLength(0);
  });

  it("mendaftarkan menu Pantauan Pemilik untuk admin dengan route /owner", () => {
    const owner = OWNER_NAV.find((item) => item.to === "/owner");
    expect(owner).toMatchObject({ label: "Pantauan Pemilik", roles: ["admin"] });
    const byPath = Object.fromEntries(ALL_ROUTES.map((item) => [item.to, item]));
    expect(byPath["/owner"]).toBeDefined();
  });

  it("Mode Owner hanya menyisakan menu baca-saja di sidebar", () => {
    const adminGroups = NAV_GROUPS.map((group) => ({
      ...group,
      items: filterNavItemsByRole(group.items, "admin"),
    }));
    const readonlyPaths = OWNER_MODE_GROUPS.flatMap((group) => group.items.map((item) => item.to));
    expect(readonlyPaths).toEqual(OWNER_MODE_ALLOWED_PATHS);
    // Tidak ada menu transaksional yang ikut tampil di mode baca-saja.
    for (const forbidden of ["/pos", "/tables", "/open-bills", "/cash", "/expenses", "/users", "/promos"]) {
      expect(readonlyPaths).not.toContain(forbidden);
    }
    for (const path of readonlyPaths) {
      expect(OWNER_MODE_ALLOWED_PATHS).toContain(path);
    }
    // Setiap menu yang muncul di sidebar operasional tetap terfilter benar di mode Owner.
    const filtered = filterOwnerModeGroups(adminGroups);
    const filteredPaths = filtered.flatMap((group) => group.items.flatMap((item) => (item.items ? item.items.map((n) => n.to) : [item.to])));
    expect(filteredPaths.every((path) => OWNER_MODE_ALLOWED_PATHS.includes(path))).toBe(true);
    expect(filteredPaths).toContain("/reports/promo");
    expect(filteredPaths).not.toContain("/pos");
  });
});
