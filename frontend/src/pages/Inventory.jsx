import { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { Download, Pencil, Plus, ScanLine } from "lucide-react";
import { api, errMsg, num, rp } from "@/lib/api";
import { CACHE_KEYS } from "@/lib/localStore";
import { loadWithCache, rangeCacheKey } from "@/lib/offlineRead";
import { PageHeader, StatCard } from "@/components/PageHeader";
import CachedDataNotice from "@/components/CachedDataNotice";
import { FormDialog } from "@/components/FormDialog";
import InventoryOpnameDialog from "@/components/InventoryOpnameDialog";
import { ConfirmDelete } from "@/components/ConfirmDelete";
import { Button } from "@/components/ui/button";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";

const TYPES = ["Bahan Baku", "Kemasan", "Barang Jadi", "Consumable"];
const FIELDS = [
  { name: "name", label: "Nama bahan", required: true },
  { name: "type", label: "Jenis", type: "select", options: TYPES.map((t) => ({ value: t, label: t })) },
  { name: "unit", label: "Satuan", required: true, placeholder: "gram / ml / pcs / kg" },
  { name: "stock", label: "Stok saat ini", type: "number" },
  { name: "min_stock", label: "Stok minimum (peringatan)", type: "number" },
  { name: "cost_per_unit", label: "Biaya per satuan (Rp)", type: "number", required: true },
];

const status = (i) => (i.stock <= 0 ? ["Habis", "text-destructive bg-destructive/15"] : i.stock <= i.min_stock ? ["Menipis", "text-rose-700 bg-rose-100 animate-pulse"] : ["Aman", "text-emerald-700 bg-emerald-100"]);

// Sumber pergerakan stok pada riwayat keluar-masuk bahan baku.
const MOVEMENT_SOURCES = [
  { value: "", label: "Semua sumber" },
  { value: "checkout", label: "Penjualan (checkout)" },
  { value: "void", label: "Void transaksi" },
  { value: "stock_opname", label: "Stok opname" },
  { value: "purchase", label: "Pembelian" },
];
const MOVEMENT_SOURCE_LABEL = { checkout: "Penjualan", void: "Void", stock_opname: "Stok Opname", purchase: "Pembelian" };
const movementSourceLabel = (s) => MOVEMENT_SOURCE_LABEL[s] || s || "-";

export default function Inventory() {
  const [items, setItems] = useState([]);
  const [dialog, setDialog] = useState(null);
  const [opnameOpen, setOpnameOpen] = useState(false);
  const [opnameHistory, setOpnameHistory] = useState([]);
  const [movements, setMovements] = useState([]);
  const [movementFilter, setMovementFilter] = useState("");
  const [fromCache, setFromCache] = useState(false);
  const [cachedAt, setCachedAt] = useState(null);

  // Fallback cache lokal: daftar bahan terakhir tetap tampil saat offline.
  // Riwayat stok opname bersifat pelengkap -> gagal tanpa cache cukup dibiarkan
  // kosong tanpa toast supaya halaman tidak terkesan rusak.
  const load = useCallback(() => loadWithCache(
    CACHE_KEYS.INVENTORY,
    async () => (await api.get("/inventory")).data,
  ).then((result) => {
    if (result.canceled) return;
    if (result.data !== undefined) setItems(Array.isArray(result.data) ? result.data : []);
    setFromCache(result.fromCache);
    setCachedAt(result.updatedAt);
    if (result.error) toast.error(errMsg(result.error));
  }), []);
  const loadOpnameHistory = useCallback(() => loadWithCache(
    "inventory/opname",
    async () => (await api.get("/inventory/opname")).data,
  ).then((result) => {
    if (result.canceled) return;
    if (result.data !== undefined) setOpnameHistory(Array.isArray(result.data) ? result.data : []);
  }), []);
  const loadMovements = useCallback(() => {
    const params = movementFilter ? { source_type: movementFilter } : {};
    return loadWithCache(
      rangeCacheKey("inventory/movements", params),
      async () => (await api.get("/inventory/movements", { params: { ...params, limit: 100 } })).data,
    ).then((result) => {
      if (result.canceled) return;
      if (result.data !== undefined) setMovements(Array.isArray(result.data) ? result.data : []);
    });
  }, [movementFilter]);
  const startOpname = async () => {
    try {
      const { data } = await api.get("/inventory");
      setItems(data);
      setOpnameOpen(true);
    } catch (error) {
      toast.error(errMsg(error));
    }
  };
  const handleDownloadPDF = async (report) => {
    try {
      const { downloadStockOpnamePDF } = await import("@/lib/stockOpnamePdf");
      downloadStockOpnamePDF(report);
    } catch (error) {
      toast.error(errMsg(error));
    }
  };
  useEffect(() => {
    load();
    loadOpnameHistory();
  }, [load, loadOpnameHistory]);
  useEffect(() => {
    loadMovements();
  }, [loadMovements]);

  const save = async (f) => {
    const body = { name: f.name, type: f.type || "Bahan Baku", unit: f.unit, stock: Number(f.stock) || 0, min_stock: Number(f.min_stock) || 0, cost_per_unit: Number(f.cost_per_unit) || 0 };
    if (dialog.id) await api.put(`/inventory/${dialog.id}`, body);
    else await api.post("/inventory", body);
    toast.success("Bahan tersimpan");
    load();
  };

  const value = items.reduce((s, i) => s + i.stock * i.cost_per_unit, 0);
  const low = items.filter((i) => i.stock <= i.min_stock).length;
  const bahanBaku = items.filter((item) => item.type?.trim().toLowerCase() === "bahan baku");

  return (
    <div>
      <PageHeader title="Stok Bahan" subtitle="Berkurang otomatis via resep saat transaksi, bertambah via pembelian.">
        <Button data-testid="start-stock-opname-button" variant="outline" onClick={startOpname}>
          <ScanLine className="h-4 w-4" />Mulai Stok Opname
        </Button>
        <Button data-testid="add-inventory-button" onClick={() => setDialog({ type: "Bahan Baku", stock: 0, min_stock: 0 })}><Plus className="mr-1 h-4 w-4" />Tambah Bahan</Button>
      </PageHeader>
      <CachedDataNotice fromCache={fromCache} updatedAt={cachedAt} />
      <div className="mb-6 grid gap-4 sm:grid-cols-3">
        <StatCard label="Jumlah bahan" value={items.length} testid="inventory-count" />
        <StatCard label="Nilai persediaan" value={rp(value)} testid="inventory-value" />
        <StatCard label="Perlu restock" value={low} tone={low ? "text-rose-600" : ""} testid="inventory-low-count" />
      </div>
      <div className="overflow-x-auto rounded-2xl border border-border bg-card">
        <Table>
          <TableHeader>
            <TableRow><TableHead>Bahan</TableHead><TableHead>Jenis</TableHead><TableHead className="text-right">Stok</TableHead><TableHead className="text-right">Biaya/satuan</TableHead><TableHead className="text-right">Nilai</TableHead><TableHead>Status</TableHead><TableHead /></TableRow>
          </TableHeader>
          <TableBody>
            {items.map((i) => {
              const [label, cls] = status(i);
              return (
                <TableRow key={i.id} data-testid={`inventory-row-${i.id}`}>
                  <TableCell><p className="font-medium">{i.name}</p><p className="font-mono text-xs text-muted-foreground">{i.id}</p></TableCell>
                  <TableCell className="text-muted-foreground">{i.type}</TableCell>
                  <TableCell data-testid={`inventory-stock-${i.id}`} className="text-right font-mono">{num(i.stock)} <span className="text-xs text-muted-foreground">{i.unit}</span></TableCell>
                  <TableCell className="text-right font-mono">{rp(i.cost_per_unit)}</TableCell>
                  <TableCell className="text-right font-mono text-muted-foreground">{rp(i.stock * i.cost_per_unit)}</TableCell>
                  <TableCell><span className={`rounded-full px-2.5 py-1 text-xs font-medium ${cls}`}>{label}</span></TableCell>
                  <TableCell>
                    <div className="flex justify-end gap-1">
                      <button data-testid={`inventory-edit-${i.id}`} onClick={() => setDialog(i)} className="grid h-9 w-9 place-items-center rounded-lg text-muted-foreground hover:text-foreground"><Pencil className="h-4 w-4" /></button>
                      <ConfirmDelete testid={`inventory-delete-${i.id}`} title={`Hapus ${i.name}?`} description="Bahan yang masih dipakai resep/produk tidak bisa dihapus."
                        onConfirm={async () => { await api.delete(`/inventory/${i.id}`); load(); }} />
                    </div>
                  </TableCell>
                </TableRow>
              );
            })}
          </TableBody>
        </Table>
      </div>
      <section className="mt-8">
        <h2 className="mb-3 text-lg font-semibold">Riwayat Stok Opname</h2>
        <div className="overflow-x-auto rounded-2xl border border-border bg-card">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Tanggal</TableHead>
                <TableHead className="text-right">Jumlah Barang</TableHead>
                <TableHead className="text-right">Nilai Kerugian</TableHead>
                <TableHead className="text-right">Nilai Surplus</TableHead>
                <TableHead />
              </TableRow>
            </TableHeader>
            <TableBody>
              {opnameHistory.map((report) => (
                <TableRow key={report.session_id}>
                  <TableCell>{new Date(report.created_at).toLocaleString("id-ID", { dateStyle: "medium", timeStyle: "short" })}</TableCell>
                  <TableCell className="text-right">{report.item_count}</TableCell>
                  <TableCell className="text-right">{rp(report.loss_total)}</TableCell>
                  <TableCell className="text-right">{rp(report.gain_total || 0)}</TableCell>
                  <TableCell className="text-right">
                    <Button type="button" variant="outline" size="sm" onClick={() => handleDownloadPDF(report)}>
                      <Download className="h-4 w-4" />Unduh Laporan PDF
                    </Button>
                  </TableCell>
                </TableRow>
              ))}
              {!opnameHistory.length && (
                <TableRow><TableCell colSpan={5} className="py-8 text-center text-muted-foreground">Belum ada riwayat stok opname.</TableCell></TableRow>
              )}
            </TableBody>
          </Table>
        </div>
      </section>
      <section className="mt-8">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
          <h2 className="text-lg font-semibold">Riwayat Keluar-Masuk Bahan</h2>
          <select
            data-testid="movement-source-filter"
            value={movementFilter}
            onChange={(e) => setMovementFilter(e.target.value)}
            className="h-10 rounded-lg border border-border bg-card px-3 text-sm outline-none focus:border-primary"
          >
            {MOVEMENT_SOURCES.map((s) => <option key={s.value} value={s.value}>{s.label}</option>)}
          </select>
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
                <TableHead>Dicatat oleh</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {movements.map((m) => (
                <TableRow key={m.id} data-testid={`movement-row-${m.id}`}>
                  <TableCell className="whitespace-nowrap text-xs text-muted-foreground">{m.created_at ? new Date(m.created_at).toLocaleString("id-ID", { dateStyle: "medium", timeStyle: "short" }) : "-"}</TableCell>
                  <TableCell>{m.inventory_name}</TableCell>
                  <TableCell>
                    <span className={`rounded-full px-2 py-0.5 text-xs font-semibold ${m.direction === "in" ? "bg-emerald-100 text-emerald-700" : "bg-destructive/10 text-destructive"}`}>
                      {m.direction === "in" ? "Masuk" : "Keluar"}
                    </span>
                  </TableCell>
                  <TableCell className="text-right font-mono">{num(m.qty)} <span className="text-xs text-muted-foreground">{m.unit}</span></TableCell>
                  <TableCell className="whitespace-nowrap text-right font-mono text-muted-foreground">{num(m.stock_before)} → {num(m.stock_after)}</TableCell>
                  <TableCell className="text-xs">{movementSourceLabel(m.source_type)}{m.source_id ? ` · ${m.source_id}` : ""}</TableCell>
                  <TableCell className="text-xs text-muted-foreground">{m.created_by_name || m.created_by || "-"}</TableCell>
                </TableRow>
              ))}
              {!movements.length && (
                <TableRow><TableCell colSpan={7} className="py-8 text-center text-muted-foreground">Belum ada riwayat pergerakan stok.</TableCell></TableRow>
              )}
            </TableBody>
          </Table>
        </div>
      </section>
      <FormDialog open={!!dialog} onOpenChange={(o) => !o && setDialog(null)} title={dialog?.id ? "Edit Bahan" : "Tambah Bahan"} fields={FIELDS} initial={dialog} onSubmit={save} testid="inventory-form" />
      <InventoryOpnameDialog
        open={opnameOpen}
        onOpenChange={setOpnameOpen}
        items={bahanBaku}
        onSaved={(report) => {
          setOpnameHistory((history) => [report, ...history.filter((item) => item.session_id !== report.session_id)].slice(0, 20));
          load();
        }}
      />
    </div>
  );
}
