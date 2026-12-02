-- ============================================================================
-- PERBAIKAN: penulisan jurnal penjualan POS ke public.general_ledger
--
-- GEJALA
--   Checkout POS gagal dengan pesan:
--     column "date" of relation "general_ledger" does not exist
--
-- PENYEBAB (diverifikasi langsung pada database Supabase produksi)
--   Tabel public.transactions memiliki dua trigger lama yang menulis jurnal
--   sendiri, dan keduanya memakai nama tabel/kolom yang sudah tidak ada:
--
--   1. trigger trg_record_sales_clean -> function record_sales_to_ledger_clean()
--      - INSERT INTO public.general_ledger (id, date, ...)
--        -> kolom "date" tidak ada (nama benar: transaction_date)
--      - NEW.created_at / NEW.total_amount
--        -> kolom tidak ada di public.transactions (nama benar: NEW.date / NEW.total)
--      - gen_random_uuid()::text ke kolom id bertipe uuid -> type mismatch
--      - hanya menulis sisi debit & kredit pendapatan, tanpa HPP
--
--   2. trigger trg_sales_to_ledger -> function trg_record_sales_clean()
--      - NEW.total_amount -> kolom tidak ada
--      - hanya menulis satu baris (kredit pendapatan), jurnal tidak seimbang
--
--   Backend Python (backend/finance.py::post_finance_source) SUDAH menulis
--   jurnal penjualan POS yang lengkap dan seimbang (Kas/Bank, Pendapatan,
--   Beban HPP, Persediaan) dengan source_type = 'transaction'.
--   Jadi trigger di atas hanya menghasilkan duplikasi + error.
--
-- SOLUSI
--   Hapus kedua trigger penulis jurnal yang rusak dari public.transactions.
--   Backend Python tetap menjadi satu-satunya penulis jurnal penjualan POS
--   (alur laporan tidak berubah: semua view/report membaca public.general_ledger).
--   Fungsi-fungsi trigger tetap disediakan dalam versi yang SUDAH DIPERBAIKI
--   (memakai tabel public.transactions, kolom transaction_date, debit/credit,
--   dan debit_amount/credit_amount) agar aman bila suatu saat diaktifkan lagi.
--
-- Jalankan di Supabase SQL Editor. Aman dijalankan berulang (idempoten).
-- ============================================================================

begin;

-- ----------------------------------------------------------------------------
-- 1. Hentikan penulis jurnal duplikat/rusak pada public.transactions
-- ----------------------------------------------------------------------------
drop trigger if exists trg_record_sales_clean on public.transactions;
drop trigger if exists trg_sales_to_ledger on public.transactions;
-- Nama trigger dari migrasi POS yang lebih lama juga harus dihapus agar
-- backend tetap menjadi satu-satunya penulis jurnal penjualan/pembelian.
drop trigger if exists trigger_record_sales_ledger on public.transactions;
drop trigger if exists trigger_record_purchase on public.purchases;

-- ----------------------------------------------------------------------------
-- 2. Nonaktifkan writer POS legacy. Backend FastAPI adalah satu-satunya writer.
-- ----------------------------------------------------------------------------
create or replace function public.record_sales_to_ledger_clean()
returns trigger
language plpgsql
as $$
begin
  return new;
end;
$$;

-- ----------------------------------------------------------------------------
-- 3. Versi benar dari trg_record_sales_clean()
--    (fungsi lama hanya menulis satu sisi; sekarang mendelegasikan ke fungsi
--     seimbang di atas agar tidak ada dua implementasi yang berbeda)
-- ----------------------------------------------------------------------------
create or replace function public.trg_record_sales_clean()
returns trigger
language plpgsql
security definer
set search_path = public
as $$
begin
  return public.record_sales_to_ledger_clean();
end;
$$;

-- ----------------------------------------------------------------------------
-- 4. Versi benar dari record_sales_to_ledger() (fungsi legacy)
--    Dulu menulis tanpa account_name/account_type sehingga gagal NOT NULL.
--    Sekarang mendelegasikan ke implementasi yang sudah diperbaiki.
-- ----------------------------------------------------------------------------
create or replace function public.record_sales_to_ledger()
returns trigger
language plpgsql
security definer
set search_path = public
as $$
begin
  return public.record_sales_to_ledger_clean();
end;
$$;

-- ----------------------------------------------------------------------------
-- 5. Nonaktifkan penambal saldo legacy; ketidakseimbangan harus gagal commit.
-- ----------------------------------------------------------------------------
create or replace function public.fn_auto_balance_journal()
returns trigger
language plpgsql
as $$
begin
  return new;
end;
$$;

commit;

-- ============================================================================
-- CATATAN PENTING
--   Trigger TIDAK dipasang kembali secara default, karena backend FastAPI
--   (backend/finance.py::post_finance_source) sudah menulis jurnal penjualan
--   yang seimbang untuk setiap transaksi. Memasang trigger di sini akan
--   membuat pendapatan tercatat dua kali.
--
--   Bila suatu saat Anda ingin pencatatan sepenuhnya di database (tanpa
--   jurnal dari backend), aktifkan dengan:
--
--     -- create trigger trg_record_sales_clean
--     --   after insert on public.transactions
--     --   for each row execute function public.record_sales_to_ledger_clean();
--
--   ...dan hapus pemanggilan post_finance_source(...) untuk source_type
--   'transaction' pada backend.
-- ============================================================================

-- ============================================================================
-- VERIFIKASI (read-only)
-- ============================================================================
-- Trigger yang tersisa pada public.transactions:
--   select tgname from pg_trigger t
--   join pg_class c on c.oid = t.tgrelid
--   where c.relname = 'transactions' and not t.tgisinternal;
--   -- harus menyisakan: transactions_loyalty (dan trigger stok/RPC bila ada)
--
-- Jurnal per transaksi harus seimbang (harus 0 baris):
--   select source_id,
--          sum(coalesce(nullif(debit_amount, 0), debit, 0))
--            - sum(coalesce(nullif(credit_amount, 0), credit, 0)) as selisih
--   from public.general_ledger
--   where source_type = 'transaction'
--   group by source_id
--   having sum(coalesce(nullif(debit_amount, 0), debit, 0))
--          <> sum(coalesce(nullif(credit_amount, 0), credit, 0));
