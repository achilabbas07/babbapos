-- ============================================================================
-- View Laba Rugi: pisahkan Pendapatan dari HPP / Beban Pokok Pendapatan
-- ----------------------------------------------------------------------------
-- MASALAH (root cause):
--   Definisi `public.view_profit_and_loss` (dibuat oleh migrate_finance_module.sql)
--   mengklasifikasikan baris berdasarkan nama akun dengan urutan CASE:
--       when lower(account_name) like '%pendapatan%' or ... then 'revenue'
--       when lower(account_name) like '%beban pokok%' or '%hpp%' ... then 'cost_of_goods_sold'
--   Karena cabang '%pendapatan%' diperiksa LEBIH DULU, akun HPP bernama
--   "Beban Pokok Pendapatan" (kode 5-50000, account_type = 'expense') ikut
--   dilabeli account_type='revenue'. Akibatnya nilai DEBIT pecahan pada HPP
--   (mis. pembalikan/pembulatan stok) dilaporkan sebagai pengurang Pendapatan
--   sehingga saldo Pendapatan menjadi tidak bulat (mis. 29.590.661,42).
--
-- PERBAIKAN:
--   Klasifikasi HPP/Beban Pokok diuji LEBIH DULU daripada pola '%pendapatan%'.
--   Selain itu ditambahkan gerbang `not (account_type = 'expense')` pada cabang
--   pendapatan sebagai jaring pengaman: nama akun apa pun yang mengandung
--   'pendapatan' dengan account_type = 'expense' TIDAK PERNAH dianggap revenue.
--   Cakupan HPP diperluas: 'beban pokok', 'hpp', 'tissu', 'bumbu',
--   'persediaan bahan', 'persediaan barang', 'air galon', 'es kristal',
--   'creamer/fullcream', 'cup/sealer', 'gas', 'bayar cemilan' — konsisten
--   dengan klasifikasi akun seri 8- (Bahan Penunjang) di finance.py.
--
-- CATATAN PENTING:
--   * View ini SENGAJA tetap hanya membaca kolom legacy `debit`/`credit`
--     (bukan sibling *_amount). Lihat migrate_hpp_bahan_penunjang_8.sql:
--     membaca kedua pasangan kolom mengubah angka laporan secara tidak benar.
--   * Idempoten (create or replace). TIDAK ada penulisan/UBAH/HAPUS data
--     pada general_ledger; hanya definisi view yang diganti.
--   * Di mesin ini DATABASE_URL memakai host langsung (IPv6-only) yang tidak
--     resolve; probe/verify harus remap ke pooler
--     aws-0-ap-southeast-1.pooler.supabase.com dengan user postgres.<ref>.
-- ============================================================================

create or replace view public.view_profit_and_loss as
select
  coalesce(gl.account_id::text, '0') as account_id,
  case
    -- HPP / Beban Pokok Pendapatan HARUS diuji lebih dulu supaya nama akun
    -- "Beban Pokok Pendapatan" tidak pernah jatuh ke cabang pendapatan.
    when lower(gl.account_name) like '%beban pokok%'
      or lower(gl.account_name) like '%hpp%'
      or lower(gl.account_name) like '%tissu%'
      or lower(gl.account_name) like '%bumbu%'
      or lower(gl.account_name) like '%persediaan bahan%'
      or lower(gl.account_name) like '%persediaan barang%'
      or lower(gl.account_name) like '%air galon%'
      or lower(gl.account_name) like '%es kristal%'
      or lower(gl.account_name) like '%fullcream%'
      or lower(gl.account_name) like '%cup/sealer%'
      or lower(gl.account_name) like '%bayar cemilan%' then 'Beban Pokok Pendapatan'
    when lower(gl.account_name) like '%pendapatan%'
      or lower(gl.account_name) like '%omset%' then 'Pendapatan'
    else coalesce(gl.account_name, 'Beban Operasional Lainnya')
  end as account_name,
  case
    when lower(gl.account_name) like '%beban pokok%'
      or lower(gl.account_name) like '%hpp%'
      or lower(gl.account_name) like '%tissu%'
      or lower(gl.account_name) like '%bumbu%'
      or lower(gl.account_name) like '%persediaan bahan%'
      or lower(gl.account_name) like '%persediaan barang%'
      or lower(gl.account_name) like '%air galon%'
      or lower(gl.account_name) like '%es kristal%'
      or lower(gl.account_name) like '%fullcream%'
      or lower(gl.account_name) like '%cup/sealer%'
      or lower(gl.account_name) like '%bayar cemilan%' then 'cost_of_goods_sold'
    when (
        lower(gl.account_name) like '%pendapatan%'
        or lower(gl.account_name) like '%omset%'
      )
      and coalesce(gl.account_type, '') <> 'expense' then 'revenue'
    when lower(gl.account_name) like '%kas%'
      or lower(gl.account_name) like '%bank%'
      or lower(gl.account_name) like '%qris%'
      or lower(gl.account_name) like '%utang%' then 'balance_sheet'
    else 'operating_expense'
  end as account_type,
  coalesce(gl.debit, 0) as total_debit,
  coalesce(gl.credit, 0) as total_credit,
  case
    when (
        lower(gl.account_name) like '%pendapatan%'
        or lower(gl.account_name) like '%omset%'
      )
      and coalesce(gl.account_type, '') <> 'expense'
      then coalesce(gl.credit, 0) - coalesce(gl.debit, 0)
    else coalesce(gl.debit, 0) - coalesce(gl.credit, 0)
  end as balance,
  gl.entry_date as transaction_date,
  to_char(gl.entry_date, 'YYYY-MM') as period_month,
  gl.created_at
from public.general_ledger as gl;

comment on view public.view_profit_and_loss is
  'Laba rugi per baris ledger. HPP/Beban Pokok Pendapatan (termasuk akun seri 8-) = cost_of_goods_sold; pendapatan asli tidak pernah memuat HPP.';

revoke all on table public.view_profit_and_loss from public, anon, authenticated;

-- ---------------------------------------------------------------------------
-- VERIFIKASI (read-only, tidak mengubah data apa pun)
-- ---------------------------------------------------------------------------
-- 1. Akun HPP tidak boleh lagi ber-account_type 'revenue'.
--    Select count(*) dari view ini harus 0:
--
--      select count(*)
--      from public.view_profit_and_loss
--      where account_type = 'revenue'
--        and (lower(account_name) like '%beban pokok%'
--             or lower(account_name) like '%hpp%');
--
-- 2. Saldo Pendapatan harus bulat (tanpa pecahan sen) untuk periode transaksi
--    yang seluruh debit/credit-nya bulat.
--
--      select account_type,
--             sum(coalesce(gl.debit,0)) dr,
--             sum(coalesce(gl.credit,0)) cr,
--             sum(case
--                   when (lower(gl.account_name) like '%pendapatan%'
--                         or lower(gl.account_name) like '%omset%')
--                     and coalesce(gl.account_type,'') <> 'expense'
--                     then coalesce(gl.credit,0) - coalesce(gl.debit,0)
--                   else coalesce(gl.debit,0) - coalesce(gl.credit,0)
--                 end) balance
--      from public.general_ledger as gl
--      where gl.entry_date >= date '2026-11-01'
--        and gl.entry_date <  date '2026-12-01'
--      group by account_type
--      order by account_type;
