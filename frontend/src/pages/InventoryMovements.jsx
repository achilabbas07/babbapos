import { useCallback, useEffect, useMemo, useState } from "react";
import { toast } from "sonner";
import { Filter, RotateCcw } from "lucide-react";
import { api, errMsg, num } from "@/lib/api";
import { CACHE_KEYS } from "@/lib/localStore";
import { loadWithCache, rangeCacheKey } from "@/lib/offlineRead";
import { PageHeader, StatCard } from "@/components/PageHeader";
import CachedDataNotice from "@/components/CachedDataNotice";
import DateRangeFilter from "@/components/DateRangeFilter";
import { Button } from "@/components/ui/button";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";

// Halaman khusus riwayat keluar-masuk stok bahan baku (`GET /inventory/movements`).
// Hanya membaca data; tidak menyentuh alur checkout/void/pembelian/opname,
// jurnal keuangan, maupun rekap shift.

const MOVEMENT_SOURCES = [
  { value: "", label: "Semua sumber" },
  { value: "checkout", label: "Penjualan (checkout)" },
  { value: "void", label: "Void transaksi" },
  { value: "stock_opname", label: "Stok opname" },
  { value: "purchase", label: "Pembelian" },
];
const MOVEMENT_SOURCE_LABEL = { checkout: "Penjualan", void: "Void", stock_opname: "Stok Opname", purchase: "Pembelian" };
const movementSourceLabel = (s) => MOVEMENT_SOURCE_LABEL[s] || s || "-";

const EMPTY_RANGE = { from: "", to: "" };

export default function InventoryMovements() {
  const [movements, setMovements] = useState([]);
  const [items, setItems] = useState([]);
  const [range, setRange] = useState(EMPTY_RANGE);
  const [inventoryFilter, setInventoryFilter] = useState("");
  const [sourceFilter, setSourceFilter] = useState("");
  const [search, setSearch] = useState("");
  const [fromCache, setFromCache] = useState(false);
  const [cachedAt, setCachedAt] = useState(null);

  const buildParams = useCallback(() => {
    const params = { limit: 500 };
    if (inventoryFilter) params.inventory_id = inventoryFilter;
    if (sourceFilter) params.source_type = sourceFilter;
    if (range.from) params.start_date = range.from;
    if (range.to) params.end_date = range.to;
    return params;
  }, [inventoryFilter, sourceFilter, range]);

  const load = useCallback(() => {
    const params = buildParams();
    return loadWithCache(
      rangeCacheKey("inventory/movements", params),
      async () => (await api.get("/inventory/movements", { params })).data,
    ).then((result) => {
      if (result.canceled) return;
      if (result.data !== undefined) setMovements(Array.isArray(result.data) ? result.data : []);
      setFromCache(result.fromCache);
      setCachedAt(result.updatedAt);
      if (result.error) toast.error(errMsg(result.error));
    });
  }, [buildParams]);

  const loadItems = useCallback(() => loadWithCache(
    CACHE_KEYS.INVENTORY,
    async () => (await api.get("/inventory")).data,
  ).then((result) => {
    if (result.canceled) return;
    if (result.data !== undefined) setItems(Array.isArray(result.data) ? result.data : []);
  }), []);

  useEffect(() => {
    load();
  }, [load]);
  useEffect(() => {
    loadItems();
  }, [loadItems]);

  const resetFilter = () => {
    setRange(EMPTY_RANGE);
    setInventoryFilter("");
    setSourceFilter("");
    setSearch("");
  };

  // Pencarian nama bahan di sisi klien (di atas filter server) supaya mengetik
  // langsung menyaring tanpa memanggil ulang API.
  const visible = useMemo(() => {
    const term = search.trim().toLowerCase();
    if (!term) return movements;
    return movements.filter((m) => String(m.inventory_name || "").toLowerCase().includes(term));
  }, [movements, search]);

  const totalIn = visible.filter((m) => m.direction === "in").length;
  const totalOut = visible.filter((m) => m.direction === "out").length;

  const sortedItems = useMemo(
    () => [...items].sort((a, b) => String(a.name || "").localeCompare(String(b.name || ""))),
    [items],
  );

  return (
    <div>
      <PageHeader
        title="Riwayat Keluar-Masuk Bahan"
        subtitle="Log mutasi stok bahan baku (checkout, void, stok opname, pembelian)."
      />
      <CachedDataNotice fromCache={fromCache} updatedAt={cachedAt} />

      <div className="mb-5 rounded-xl border border-border bg-card p-4">
        <div className="mb-3 flex flex-wrap items-end gap-3">
          <label className="flex flex-col gap-1.5 text-sm font-medium text-muted-foreground">
            Nama Bahan
            <select
              data-testid="movement-inventory-filter"
              value={inventoryFilter}
              onChange={(e) => setInventoryFilter(e.target.value)}
              className="h-11 min-w-[12rem] rounded-lg border border-border bg-background px-3 text-base text-foreground outline-none focus:border-primary"
            >
              <option value="">Semua bahan</option>
              {sortedItems.map((i) => (
                <option key={i.id} value={i.id}>{i.name}</option>
              ))}
            </select>
          </label>
          <label className="flex flex-col gap-1.5 text-sm font-medium text-muted-foreground">
            Sumber
            <select
              data-testid="movement-source-filter"
              value={sourceFilter}
              onChange={(e) => setSourceFilter(e.target.value)}
              className="h-11 min-w-[10rem] rounded-lg border border-border bg-background px-3 text-base text-foreground outline-none focus:border-primary"
            >
              {MOVEMENT_SOURCES.map((s) => <option key={s.value} value={s.value}>{s.label}</option>)}
            </select>
          </label>
          <label className="flex flex-col gap-1.5 text-sm font-medium text-muted-foreground">
            Cari
            <input
              data-testid="movement-search-input"
              type="search"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Cari nama bahan…"
              className="h-11 min-w-[12rem] rounded-lg border border-border bg-background px-3 text-base text-foreground outline-none focus:border-primary"
            />
          </label>
          <Button data-testid="movement-reset-filter" variant="outline" onClick={resetFilter} className="h-11">
            <RotateCcw className="mr-1 h-4 w-4" />Reset Filter
          </Button>
          <Button data-testid="movement-apply-filter" onClick={() => load()} className="h-11">
            <Filter className="mr-1 h-4 w-4" />Terapkan
          </Button>
        </div>
        <DateRangeFilter from={range.from} to={range.to} onChange={setRange} testidPrefix="movement-date-filter" />
      </div>

      <div className="mb-6 grid gap-4 sm:grid-cols-3">
        <StatCard label="Total mutasi" value={visible.length} testid="movement-count" />
        <StatCard label="Masuk" value={totalIn} tone="text-emerald-600" testid="movement-in-count" />
        <StatCard label="Keluar" value={totalOut} tone="text-destructive" testid="movement-out-count" />
      </div>

      <div className="overflow-x-auto rounded-2xl border border-border bg-card">
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Waktu</TableHead>
              <TableHead>Bahan</TableHead>
              <TableHead>Mutasi</TableHead>
              <TableHead className="text-right">Jumlah</TableHead>
              <TableHead className="text-right">Stok Sebelum → Sesudah</TableHead>
              <TableHead>Sumber</TableHead>
              <TableHead>Pencatat / Catatan</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {visible.map((m) => (
              <TableRow key={m.id} data-testid={`movement-row-${m.id}`}>
                <TableCell className="whitespace-nowrap text-xs text-muted-foreground">
                  {m.created_at ? new Date(m.created_at).toLocaleString("id-ID", { dateStyle: "medium", timeStyle: "short" }) : "-"}
                </TableCell>
                <TableCell>{m.inventory_name}</TableCell>
                <TableCell>
                  <span className={`rounded-full px-2 py-0.5 text-xs font-semibold ${m.direction === "in" ? "bg-emerald-100 text-emerald-700" : "bg-destructive/10 text-destructive"}`}>
                    {m.direction === "in" ? "Masuk" : "Keluar"}
                  </span>
                </TableCell>
                <TableCell className="text-right font-mono">{num(m.qty)} <span className="text-xs text-muted-foreground">{m.unit}</span></TableCell>
                <TableCell className="whitespace-nowrap text-right font-mono text-muted-foreground">{num(m.stock_before)} → {num(m.stock_after)}</TableCell>
                <TableCell className="text-xs">{movementSourceLabel(m.source_type)}{m.source_id ? ` · ${m.source_id}` : ""}</TableCell>
                <TableCell className="text-xs text-muted-foreground">
                  {m.created_by_name || m.created_by || "-"}
                  {m.notes ? <span className="block text-[11px]">{m.notes}</span> : null}
                </TableCell>
              </TableRow>
            ))}
            {!visible.length && (
              <TableRow><TableCell colSpan={7} className="py-8 text-center text-muted-foreground">Belum ada riwayat pergerakan stok.</TableCell></TableRow>
            )}
          </TableBody>
        </Table>
      </div>
    </div>
  );
}
