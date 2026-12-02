alter table public.general_ledger
  add column if not exists transaction_date date,
  add column if not exists source_type text,
  add column if not exists source_id text,
  add column if not exists account_code text,
  add column if not exists debit_amount numeric(16, 2),
  add column if not exists credit_amount numeric(16, 2);
alter table public.general_ledger
  add column if not exists account_id uuid;

-- Database lama dapat memiliki penjaga general_ledger_balance_guard.
-- Nonaktifkan sebelum update/backfill agar constraint trigger warisan tidak
-- memblokir koreksi data historis; guard diaktifkan kembali di akhir file.
do $guard$
begin
  if exists (
    select 1
    from pg_trigger
    where tgrelid = 'public.general_ledger'::regclass
      and tgname = 'general_ledger_balance_guard'
      and not tgisinternal
  ) then
    alter table public.general_ledger disable trigger general_ledger_balance_guard;
  end if;
  if exists (
    select 1
    from pg_trigger
    where tgrelid = 'public.general_ledger'::regclass
      and tgname = 'general_ledger_integrity_before_write'
      and not tgisinternal
  ) then
    alter table public.general_ledger disable trigger general_ledger_integrity_before_write;
  end if;
end
$guard$;

update public.general_ledger as ledger
set
  account_code = account.account_code,
  account_id = nullif(to_jsonb(master_account)->>'id', '')::uuid,
  debit_amount = coalesce(ledger.debit, 0),
  credit_amount = coalesce(ledger.credit, 0),
  account_name = coalesce(
    nullif(btrim(to_jsonb(master_account)->>'account_name'), ''),
    nullif(btrim(to_jsonb(master_account)->>'nama_akun'), ''),
    nullif(btrim(to_jsonb(master_account)->>'name'), '')
  )
from public.chart_of_accounts as master_account
cross join lateral (
  select coalesce(
    nullif(to_jsonb(master_account)->>'account_code', ''),
    nullif(to_jsonb(master_account)->>'kode_akun', ''),
    nullif(to_jsonb(master_account)->>'code', ''),
    nullif(to_jsonb(master_account)->>'kode', '')
  ) as account_code
) as account
where ledger.source_type = 'transaction'
  and account.account_code in ('1-10001', '4-40000')
  and (
    ledger.account_code = account.account_code
    or (
      account.account_code = '4-40000'
      and ledger.account_code = '4-40001'
      and ledger.account_type = 'revenue'
      and ledger.credit > 0
    )
    or (
      account.account_code = '1-10001'
      and ledger.account_type = 'asset'
      and ledger.debit > 0
      and ledger.account_name in ('Kas', 'Akun belum diklasifikasikan')
    )
    or (
      account.account_code = '4-40000'
      and ledger.account_type = 'revenue'
      and ledger.credit > 0
      and ledger.account_name in ('Penjualan', 'Pendapatan Penjualan', 'Pendapatan', 'Akun belum diklasifikasikan')
    )
  );

update public.general_ledger
set transaction_date = entry_date
where transaction_date is null;

alter table public.general_ledger
  alter column transaction_date set default current_date,
  alter column transaction_date set not null;

drop index if exists public.general_ledger_source_line_uidx;
create index if not exists general_ledger_source_entry_idx
  on public.general_ledger (source_type, source_id, entry_id)
  where source_id is not null;

with transaction_entries as materialized (
  select
    gen_random_uuid() as entry_id,
    t.id::text as source_id,
    t.date::date as entry_date,
    'Penjualan ' || t.id as description,
    t.total as total,
    t.method,
    t."userId" as created_by,
    round(coalesce(cost.amount, 0), 2) as cost_of_goods
  from public.transactions t
  cross join lateral (
    select sum(
      coalesce(nullif(item ->> 'hpp', '')::numeric, 0)
      * coalesce(nullif(item ->> 'qty', '')::numeric, 0)
    ) as amount
    from jsonb_array_elements(coalesce(t.items_json, '[]'::jsonb)) as item
  ) cost
  where t.total > 0 or coalesce(cost.amount, 0) > 0
)
insert into public.general_ledger
  (entry_id, transaction_date, entry_date, description, account_name, account_type, account_code, account_id,
   debit, credit, debit_amount, credit_amount, created_by, source_type, source_id)
select
  entry_id,
  entry_date,
  entry_date,
  description,
  coalesce(
    nullif(btrim(to_jsonb(master_account)->>'account_name'), ''),
    nullif(btrim(to_jsonb(master_account)->>'nama_akun'), ''),
    nullif(btrim(to_jsonb(master_account)->>'name'), '')
  ),
  line.account_type,
  line.account_code,
  nullif(to_jsonb(master_account)->>'id', '')::uuid,
  line.debit,
  line.credit,
  line.debit,
  line.credit,
  created_by,
  'transaction',
  source_id
from transaction_entries
cross join lateral (
  values
    (
      case when method = 'Cash' then '1-10001' else '1-10002' end,
      'asset',
      total::numeric,
      0::numeric
    ),
    (
      '4-40000',
      'revenue',
      0::numeric,
      total::numeric
    ),
    ('5-50000', 'expense', cost_of_goods, 0::numeric),
    ('1-10003', 'asset', 0::numeric, cost_of_goods)
) as line(account_code, account_type, debit, credit)
join lateral (
  select account.*
  from public.chart_of_accounts as account
  where coalesce(
    nullif(to_jsonb(account)->>'account_code', ''),
    nullif(to_jsonb(account)->>'kode_akun', ''),
    nullif(to_jsonb(account)->>'code', ''),
    nullif(to_jsonb(account)->>'kode', '')
  ) = line.account_code
  limit 1
) as master_account on true
where (line.debit > 0 or line.credit > 0)
  and not exists (
    select 1
    from public.general_ledger existing
    where existing.source_type = 'transaction'
      and existing.source_id = transaction_entries.source_id
  );

with purchase_entries as materialized (
  select
    gen_random_uuid() as entry_id,
    p.id::text as source_id,
    p.date::date as entry_date,
    'Pembelian persediaan ' || p.id as description,
    p.total_cost as amount,
    p."userId" as created_by
  from public.purchases p
  where p.total_cost > 0
)
insert into public.general_ledger
  (entry_id, transaction_date, entry_date, description, account_name, account_type, account_code, account_id,
   debit, credit, debit_amount, credit_amount, created_by, source_type, source_id)
select
  entry_id,
  entry_date,
  entry_date,
  description,
  coalesce(
    nullif(btrim(to_jsonb(master_account)->>'account_name'), ''),
    nullif(btrim(to_jsonb(master_account)->>'nama_akun'), ''),
    nullif(btrim(to_jsonb(master_account)->>'name'), '')
  ),
  line.account_type,
  line.account_code,
  nullif(to_jsonb(master_account)->>'id', '')::uuid,
  line.debit,
  line.credit,
  line.debit,
  line.credit,
  created_by,
  'purchase',
  source_id
from purchase_entries
cross join lateral (
  values
    ('1-10003', 'asset', amount::numeric, 0::numeric),
    ('1-10001', 'asset', 0::numeric, amount::numeric)
) as line(account_code, account_type, debit, credit)
join lateral (
  select account.*
  from public.chart_of_accounts as account
  where coalesce(
    nullif(to_jsonb(account)->>'account_code', ''),
    nullif(to_jsonb(account)->>'kode_akun', ''),
    nullif(to_jsonb(account)->>'code', ''),
    nullif(to_jsonb(account)->>'kode', '')
  ) = line.account_code
  limit 1
) as master_account on true
where not exists (
  select 1
  from public.general_ledger existing
  where existing.source_type = 'purchase'
    and existing.source_id = purchase_entries.source_id
);

with expense_entries as materialized (
  select
    gen_random_uuid() as entry_id,
    e.id::text as source_id,
    e.date::date as entry_date,
    coalesce(nullif(btrim(e.description), ''), 'Pengeluaran ' || e.category) as description,
    coalesce(
      case
        when exists (
          select 1
          from public.chart_of_accounts account
          where coalesce(
            nullif(to_jsonb(account)->>'account_code', ''),
            nullif(to_jsonb(account)->>'kode_akun', ''),
            nullif(to_jsonb(account)->>'code', ''),
            nullif(to_jsonb(account)->>'kode', '')
          ) = category.account_code
        ) then category.account_code
      end,
      '6-9999'
    ) as expense_account_code,
    e.amount as amount,
    e."userId" as created_by,
    e.category
  from public.expenses e
  left join lateral (
    select nullif(btrim(expense_category.account_code), '') as account_code
    from public.expense_categories expense_category
    where expense_category.id::text = to_jsonb(e)->>'category_id'
       or lower(btrim(expense_category.name)) = lower(btrim(e.category))
    order by (expense_category.id::text = to_jsonb(e)->>'category_id') desc
    limit 1
  ) category on true
  where e.amount > 0
)
insert into public.general_ledger
  (entry_id, transaction_date, entry_date, description, account_name, account_type, account_code, account_id,
   debit, credit, debit_amount, credit_amount, created_by, source_type, source_id)
select
  entry_id,
  entry_date,
  entry_date,
  description,
  coalesce(
    nullif(btrim(to_jsonb(master_account)->>'account_name'), ''),
    nullif(btrim(to_jsonb(master_account)->>'nama_akun'), ''),
    nullif(btrim(to_jsonb(master_account)->>'name'), '')
  ),
  line.account_type,
  line.account_code,
  nullif(to_jsonb(master_account)->>'id', '')::uuid,
  line.debit,
  line.credit,
  line.debit,
  line.credit,
  created_by,
  'expense',
  source_id
from expense_entries
cross join lateral (
  values
    (expense_account_code, 'expense', amount::numeric, 0::numeric),
    ('1-10001', 'asset', 0::numeric, amount::numeric)
) as line(account_code, account_type, debit, credit)
join lateral (
  select account.*
  from public.chart_of_accounts as account
  where coalesce(
    nullif(to_jsonb(account)->>'account_code', ''),
    nullif(to_jsonb(account)->>'kode_akun', ''),
    nullif(to_jsonb(account)->>'code', ''),
    nullif(to_jsonb(account)->>'kode', '')
  ) = line.account_code
  limit 1
) as master_account on true
where not exists (
  select 1
  from public.general_ledger existing
  where existing.source_type = 'expense'
    and existing.source_id = expense_entries.source_id
);

do $verify_backfill$
declare
  v_invalid_sources text;
begin
  with expected_sources as (
    select 'transaction'::text as source_type, t.id::text as source_id
    from public.transactions t
    cross join lateral (
      select sum(
        coalesce(nullif(item ->> 'hpp', '')::numeric, 0)
        * coalesce(nullif(item ->> 'qty', '')::numeric, 0)
      ) as amount
      from jsonb_array_elements(coalesce(t.items_json, '[]'::jsonb)) as item
    ) cost
    where t.total > 0 or coalesce(cost.amount, 0) > 0
    union all
    select 'purchase', p.id::text
    from public.purchases p
    where p.total_cost > 0
    union all
    select 'expense', e.id::text
    from public.expenses e
    where e.amount > 0
  ),
  ledger_totals as (
    select
      source_type,
      source_id,
      count(*) as row_count,
      count(distinct entry_id) as entry_count,
      sum(coalesce(nullif(debit_amount, 0), debit, 0)) as debit_total,
      sum(coalesce(nullif(credit_amount, 0), credit, 0)) as credit_total
    from public.general_ledger
    where source_type in ('transaction', 'purchase', 'expense')
      and source_id is not null
    group by source_type, source_id
  )
  select string_agg(expected.source_type || ':' || expected.source_id, ', ')
    into v_invalid_sources
  from expected_sources expected
  left join ledger_totals totals
    on totals.source_type = expected.source_type
   and totals.source_id = expected.source_id
  where coalesce(totals.row_count, 0) = 0
     or coalesce(totals.entry_count, 0) <> 1
     or abs(coalesce(totals.debit_total, 0) - coalesce(totals.credit_total, 0)) >= 0.01;

  if v_invalid_sources is not null then
    raise exception 'Backfill general_ledger tidak lengkap/tidak seimbang untuk sumber: %',
      v_invalid_sources;
  end if;
end
$verify_backfill$;

create or replace view public.view_balance_sheet as
with account_balances as (
  select
    account_name,
    account_type,
    sum(
      case
        when account_type = 'asset' then debit - credit
        else credit - debit
      end
    ) as balance
  from public.general_ledger
  where account_type in ('asset', 'liability', 'equity')
  group by account_name, account_type
  having sum(
    case
      when account_type = 'asset' then debit - credit
      else credit - debit
    end
  ) <> 0
)
select account_name, account_type, balance
from account_balances
union all
select
  'Laba tahun berjalan',
  'equity',
  sum(
    case
      when account_type = 'revenue' then subtotal_balance
      else -subtotal_balance
    end
  ) as balance
from public.view_profit_and_loss_summary
having sum(
  case
    when account_type = 'revenue' then subtotal_balance
    else -subtotal_balance
  end
) <> 0;

do $guard$
begin
  if exists (
    select 1
    from pg_trigger
    where tgrelid = 'public.general_ledger'::regclass
      and tgname = 'general_ledger_balance_guard'
      and not tgisinternal
  ) then
    alter table public.general_ledger enable trigger general_ledger_balance_guard;
  end if;
  if exists (
    select 1
    from pg_trigger
    where tgrelid = 'public.general_ledger'::regclass
      and tgname = 'general_ledger_integrity_before_write'
      and not tgisinternal
  ) then
    alter table public.general_ledger enable trigger general_ledger_integrity_before_write;
  end if;
end
$guard$;
