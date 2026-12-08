"""Recreate view_profit_and_loss so HPP / Beban Pokok Pendapatan is never revenue.

Revision ID: 0019_profit_loss_revenue_classification
Revises: 0018_general_ledger_integrity
"""
from pathlib import Path

from alembic import op

revision = "0019_profit_loss_revenue_classification"
down_revision = "0018_general_ledger_integrity"
branch_labels = None
depends_on = None


def upgrade():
    sql = (
        Path(__file__).resolve().parents[2]
        / "supabase"
        / "migrate_profit_loss_revenue_classification.sql"
    )
    op.execute(sql.read_text(encoding="utf-8"))


def downgrade():
    # View ini idempoten dan hanya mengganti definisi (bukan data). Kembalikan
    # ke definisi lama (urutan '%pendapatan%' sebelum HPP) bila diperlukan.
    op.execute(
        """
        create or replace view public.view_profit_and_loss as
        select
          coalesce(gl.account_id::text, '0') as account_id,
          case
            when lower(gl.account_name) like '%pendapatan%'
              or lower(gl.account_name) like '%omset%' then 'Pendapatan'
            when lower(gl.account_name) like '%beban pokok%'
              or lower(gl.account_name) like '%hpp%'
              or lower(gl.account_name) like '%tissu%'
              or lower(gl.account_name) like '%bumbu%'
              or lower(gl.account_name) like '%persediaan bahan%'
              or lower(gl.account_name) like '%persediaan barang%' then 'Beban Pokok Pendapatan'
            else coalesce(gl.account_name, 'Beban Operasional Lainnya')
          end as account_name,
          case
            when lower(gl.account_name) like '%pendapatan%'
              or lower(gl.account_name) like '%omset%' then 'revenue'
            when lower(gl.account_name) like '%beban pokok%'
              or lower(gl.account_name) like '%hpp%'
              or lower(gl.account_name) like '%tissu%'
              or lower(gl.account_name) like '%bumbu%'
              or lower(gl.account_name) like '%persediaan bahan%'
              or lower(gl.account_name) like '%persediaan barang%' then 'cost_of_goods_sold'
            when lower(gl.account_name) like '%kas%'
              or lower(gl.account_name) like '%bank%'
              or lower(gl.account_name) like '%qris%'
              or lower(gl.account_name) like '%utang%' then 'balance_sheet'
            else 'operating_expense'
          end as account_type,
          coalesce(gl.debit, 0) as total_debit,
          coalesce(gl.credit, 0) as total_credit,
          case
            when lower(gl.account_name) like '%pendapatan%'
              or lower(gl.account_name) like '%omset%'
              then coalesce(gl.credit, 0) - coalesce(gl.debit, 0)
            else coalesce(gl.debit, 0) - coalesce(gl.credit, 0)
          end as balance,
          gl.entry_date as transaction_date,
          to_char(gl.entry_date, 'YYYY-MM') as period_month,
          gl.created_at
        from public.general_ledger as gl;
        """
    )
