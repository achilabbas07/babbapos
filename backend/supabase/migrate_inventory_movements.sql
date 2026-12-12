-- Riwayat pergerakan stok bahan baku (keluar-masuk).
--
-- Konteks: stok `inventory.stock` berubah lewat beberapa jalur (checkout
-- mengurangi, void menambah, stok opname menyesuaikan, pembelian menambah via
-- trigger `purchases_add_stock`). Sebelum migrasi ini tidak ada tabel yang
-- merekam mutasi per bahan. Tabel ini mengisi celah audit tersebut.
--
-- AMAN dijalankan berulang kali:
--   * semua pembuatan memakai `IF NOT EXISTS` (tabel & index);
--   * tidak ada UPDATE/DELETE -> data lama TIDAK diubah;
--   * murni tabel baru -> tidak menyentuh alur checkout/void/opname/pembelian,
--     jurnal keuangan, rekap shift, maupun trigger yang sudah berjalan.
--
-- Catatan: penulisan baris SELALU dilakukan backend lewat helper di
-- `backend/variants.py` (di dalam koneksi/transaksi database yang sama dengan
-- perubahan stok). Kode sengaja TAHAN bila tabel ini belum ada (log dilewati),
-- sehingga migrasi boleh diterapkan kapan saja tanpa memutus operasi.

-- ---------- 1. Tabel riwayat pergerakan stok ----------
create table if not exists public.inventory_movements (
  id            text primary key,
  inventory_id  text not null references public.inventory(id) on update cascade on delete restrict,
  direction     text not null check (direction in ('in', 'out')),
  source_type   text not null check (source_type in ('checkout', 'void', 'stock_opname', 'purchase')),
  source_id     text,
  qty           numeric(14, 3) not null check (qty >= 0),   -- besaran mutasi (selalu positif)
  stock_before  numeric(14, 3) not null default 0,
  stock_after   numeric(14, 3) not null default 0,
  notes         text not null default '',
  created_by    text references public.users(id) on delete set null,
  created_at    timestamptz not null default now()
);

-- ---------- 2. Index pencarian ----------
create index if not exists inventory_movements_inventory_idx
  on public.inventory_movements (inventory_id);
create index if not exists inventory_movements_created_at_idx
  on public.inventory_movements (created_at desc);

-- ---------- 3. Keamanan (konsisten dengan tabel supabase lain) ----------
alter table public.inventory_movements enable row level security;
revoke all on table public.inventory_movements from public, anon, authenticated;

-- Tidak ada perubahan pada alur checkout, HPP, stok, jurnal, thermal printing,
-- shift report, maupun trigger pembelian. Tabel ini murni riwayat pergerakan.
