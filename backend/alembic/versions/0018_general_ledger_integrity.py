"""Enforce balanced, mapped, idempotent general-ledger writes.

Revision ID: 0018_general_ledger_integrity
Revises: 0017_pos_sales_trigger_dedup
"""
from pathlib import Path

from alembic import op

revision = "0018_general_ledger_integrity"
down_revision = "0017_pos_sales_trigger_dedup"
branch_labels = None
depends_on = None


def upgrade():
    cash_movement_sql = (
        Path(__file__).resolve().parents[2]
        / "supabase"
        / "migrate_cash_movement_journal_entry_id.sql"
    )
    op.execute(cash_movement_sql.read_text(encoding="utf-8"))
    op.execute(
        """
        alter table public.general_ledger
          add column if not exists source_type text,
          add column if not exists source_id text,
          add column if not exists account_code text,
          add column if not exists account_id uuid,
          add column if not exists debit_amount numeric(16, 2),
          add column if not exists credit_amount numeric(16, 2);

        create table if not exists public.general_ledger_balance_exempt (
          entry_id uuid primary key,
          reason text not null default 'legacy unbalanced entry (pre-guard snapshot)',
          created_at timestamptz not null default now()
        );
        alter table public.general_ledger_balance_exempt enable row level security;
        revoke all on table public.general_ledger_balance_exempt from public, anon, authenticated;

        drop index if exists public.general_ledger_source_line_uidx;
        create index if not exists general_ledger_source_entry_idx
          on public.general_ledger (source_type, source_id, entry_id)
          where source_id is not null;

        create or replace function public.fn_general_ledger_assert_balanced(
          p_source_type text,
          p_source_id text,
          p_entry_id uuid
        )
        returns void
        language plpgsql
        as $$
        declare
          v_debit numeric;
          v_credit numeric;
        begin
          if p_source_type is not null and p_source_id is not null then
            select coalesce(sum(coalesce(nullif(debit_amount, 0), debit, 0)), 0),
                   coalesce(sum(coalesce(nullif(credit_amount, 0), credit, 0)), 0)
              into v_debit, v_credit
            from public.general_ledger
            where source_type = p_source_type and source_id = p_source_id;

            if abs(v_debit - v_credit) >= 0.01 then
              raise exception
                'Unbalanced general_ledger source: source_type=%, source_id=%, entry_id=%, debit=%, credit=%',
                p_source_type, p_source_id, p_entry_id, v_debit, v_credit
                using errcode = 'check_violation';
            end if;
          end if;

          if p_entry_id is not null then
            if exists (
              select 1 from public.general_ledger_balance_exempt
              where entry_id = p_entry_id
            ) then
              return;
            end if;

            select coalesce(sum(coalesce(nullif(debit_amount, 0), debit, 0)), 0),
                   coalesce(sum(coalesce(nullif(credit_amount, 0), credit, 0)), 0)
              into v_debit, v_credit
            from public.general_ledger
            where entry_id = p_entry_id;

            if abs(v_debit - v_credit) >= 0.01 then
              raise exception
                'Unbalanced general_ledger entry: source_type=%, source_id=%, entry_id=%, debit=%, credit=%',
                p_source_type, p_source_id, p_entry_id, v_debit, v_credit
                using errcode = 'check_violation';
            end if;
          end if;
        end;
        $$;

        create or replace function public.fn_general_ledger_balance_guard()
        returns trigger
        language plpgsql
        as $$
        begin
          if tg_op = 'INSERT' then
            perform public.fn_general_ledger_assert_balanced(new.source_type, new.source_id, new.entry_id);
          elsif tg_op = 'DELETE' then
            perform public.fn_general_ledger_assert_balanced(old.source_type, old.source_id, old.entry_id);
          else
            perform public.fn_general_ledger_assert_balanced(old.source_type, old.source_id, old.entry_id);
            if new.source_type is distinct from old.source_type
               or new.source_id is distinct from old.source_id
               or new.entry_id is distinct from old.entry_id then
              perform public.fn_general_ledger_assert_balanced(new.source_type, new.source_id, new.entry_id);
            end if;
          end if;
          return null;
        end;
        $$;

        create or replace function public.fn_general_ledger_validate_write()
        returns trigger
        language plpgsql
        as $$
        declare
          v_count integer;
          v_account_name text;
          v_category text;
          v_expected_type text;
          v_lock_key text;
        begin
          if new.entry_id is null or new.source_id is null or btrim(new.source_id) = '' then
            raise exception 'general_ledger requires entry_id and source_id';
          end if;
          if new.source_type is not null and btrim(new.source_type) = '' then
            raise exception 'general_ledger source_type must be NULL or non-empty';
          end if;
          if new.source_type is null and new.source_id <> new.entry_id::text then
            raise exception 'Manual journals must use entry_id as source_id';
          end if;
          if new.account_code is null or btrim(new.account_code) = ''
             or new.account_name is null or btrim(new.account_name) = ''
             or new.account_type is null
             or new.account_type not in ('asset', 'liability', 'equity', 'revenue', 'expense') then
            raise exception
              'general_ledger requires valid account_code, account_name, and account_type; source_type=%, source_id=%, entry_id=%',
              new.source_type, new.source_id, new.entry_id;
          end if;
          if new.debit is null or new.credit is null
             or new.debit_amount is null or new.credit_amount is null
             or new.debit < 0 or new.credit < 0
             or new.debit_amount <> new.debit or new.credit_amount <> new.credit
             or (new.debit > 0) = (new.credit > 0) then
            raise exception
              'Invalid or inconsistent general_ledger amounts; source_type=%, source_id=%, entry_id=%',
              new.source_type, new.source_id, new.entry_id;
          end if;
          if exists (
            select 1 from public.general_ledger_balance_exempt
            where entry_id = new.entry_id
          ) then
            raise exception 'Legacy exempt entry_id cannot be reused: %', new.entry_id;
          end if;

          v_lock_key := coalesce(new.source_type, '<manual>') || chr(31) || new.source_id;
          perform pg_advisory_xact_lock(hashtextextended(v_lock_key, 0));

          select count(*),
                 min(coalesce(
                   nullif(btrim(to_jsonb(account)->>'account_name'), ''),
                   nullif(btrim(to_jsonb(account)->>'nama_akun'), ''),
                   nullif(btrim(to_jsonb(account)->>'name'), '')
                 )),
                 min(coalesce(
                   nullif(btrim(to_jsonb(account)->>'account_category'), ''),
                   nullif(btrim(to_jsonb(account)->>'kategori_akun'), ''),
                   nullif(btrim(to_jsonb(account)->>'category'), '')
                 ))
            into v_count, v_account_name, v_category
          from public.chart_of_accounts as account
          where coalesce(
            nullif(to_jsonb(account)->>'account_code', ''),
            nullif(to_jsonb(account)->>'kode_akun', ''),
            nullif(to_jsonb(account)->>'code', ''),
            nullif(to_jsonb(account)->>'kode', '')
          ) = new.account_code;

          if v_count <> 1 or v_account_name is null or v_category is null
             or lower(btrim(v_account_name)) <> lower(btrim(new.account_name)) then
            raise exception
              'general_ledger account does not match Chart of Accounts: code=%, name=%, source_type=%, source_id=%, entry_id=%',
              new.account_code, new.account_name, new.source_type, new.source_id, new.entry_id;
          end if;

          v_category := lower(btrim(v_category));
          v_expected_type := case
            when v_category in ('asset', 'assets', 'aset', 'aktiva', 'kas', 'cash')
              or v_category like 'aset %' or v_category like 'asset %' then 'asset'
            when v_category in ('liability', 'liabilities', 'liabilitas', 'kewajiban', 'utang', 'hutang')
              or v_category like 'liabilit%' or v_category like 'utang %' or v_category like 'hutang %' then 'liability'
            when v_category in ('equity', 'ekuitas', 'modal')
              or v_category like 'modal %' or v_category like 'ekuitas %' then 'equity'
            when v_category in ('revenue', 'pendapatan', 'income')
              or v_category like 'pendapatan %' or v_category like 'revenue %' then 'revenue'
            when v_category in ('expense', 'expenses', 'beban', 'biaya', 'cost_of_goods_sold', 'operating_expense', 'bahan penunjang')
              or v_category like 'beban %' or v_category like 'biaya %' then 'expense'
            when v_category = 'balance_sheet' then case left(new.account_code, 1)
              when '1' then 'asset'
              when '2' then 'liability'
              when '3' then 'equity'
              when '4' then 'revenue'
              when '5' then 'expense'
              when '6' then 'expense'
              when '8' then 'expense'
              else null
            end
            else case left(new.account_code, 1)
              when '1' then 'asset'
              when '2' then 'liability'
              when '3' then 'equity'
              when '4' then 'revenue'
              when '5' then 'expense'
              when '6' then 'expense'
              when '8' then 'expense'
              else null
            end
          end;

          if v_expected_type is null or new.account_type is distinct from v_expected_type then
            raise exception
              'general_ledger account_type does not match Chart of Accounts: code=%, type=%, expected=%, source_type=%, source_id=%, entry_id=%',
              new.account_code, new.account_type, v_expected_type, new.source_type, new.source_id, new.entry_id;
          end if;

          if tg_op = 'INSERT' and exists (
            select 1 from public.general_ledger existing
            where existing.source_id = new.source_id
              and existing.source_type is not distinct from new.source_type
              and existing.xmin::text <> pg_current_xact_id()::text
          ) then
            raise exception
              'general_ledger source already has a journal: source_type=%, source_id=%, entry_id=%',
              new.source_type, new.source_id, new.entry_id;
          end if;

          if tg_op = 'INSERT' and exists (
            select 1 from public.general_ledger existing
            where existing.entry_id = new.entry_id
              and existing.xmin::text <> pg_current_xact_id()::text
          ) then
            raise exception 'general_ledger entry_id cannot be reused: %', new.entry_id;
          end if;

          if exists (
            select 1 from public.general_ledger existing
            where existing.entry_id = new.entry_id
              and (existing.source_type is distinct from new.source_type
                   or existing.source_id is distinct from new.source_id)
          ) then
            raise exception
              'general_ledger entry_id cannot span sources: source_type=%, source_id=%, entry_id=%',
              new.source_type, new.source_id, new.entry_id;
          end if;

          return new;
        end;
        $$;

        drop trigger if exists general_ledger_integrity_before_write on public.general_ledger;
        create trigger general_ledger_integrity_before_write
          before insert or update on public.general_ledger
          for each row execute function public.fn_general_ledger_validate_write();

        drop trigger if exists general_ledger_balance_guard on public.general_ledger;
        create constraint trigger general_ledger_balance_guard
          after insert or update or delete on public.general_ledger
          deferrable initially deferred
          for each row execute function public.fn_general_ledger_balance_guard();

        do $$
        declare
          trigger_row record;
        begin
          for trigger_row in
            select trigger_data.tgname, relation_data.relname, namespace_data.nspname
            from pg_trigger trigger_data
            join pg_class relation_data on relation_data.oid = trigger_data.tgrelid
            join pg_namespace namespace_data on namespace_data.oid = relation_data.relnamespace
            join pg_proc procedure_data on procedure_data.oid = trigger_data.tgfoid
            where namespace_data.nspname = 'public'
              and relation_data.relname = 'general_ledger'
              and not trigger_data.tgisinternal
              and procedure_data.proname in ('fn_auto_balance_journal', 'fn_final_check_and_balance_by_date')
          loop
            execute format('drop trigger %I on %I.%I',
              trigger_row.tgname, trigger_row.nspname, trigger_row.relname);
          end loop;
        end;
        $$;

        create or replace function public.fn_auto_balance_journal()
        returns trigger language plpgsql as $$
        begin
          return new;
        end;
        $$;

        create or replace function public.fn_final_check_and_balance_by_date()
        returns trigger language plpgsql as $$
        begin
          return new;
        end;
        $$;

        create or replace function public.record_sales_to_ledger_clean()
        returns trigger language plpgsql as $$
        begin
          return new;
        end;
        $$;

        create or replace function public.trg_record_sales_clean()
        returns trigger language plpgsql as $$
        begin
          return new;
        end;
        $$;

        create or replace function public.record_sales_to_ledger()
        returns trigger language plpgsql as $$
        begin
          return new;
        end;
        $$;
        """
    )


def downgrade():
    raise RuntimeError(
        "Downgrade dilakukan manual; mengembalikan writer/guard lama dapat membuat jurnal tidak seimbang"
    )
