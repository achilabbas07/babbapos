"""Remove legacy POS and purchase ledger writer triggers.

Revision ID: 0017_pos_sales_trigger_dedup
Revises: 0016_cash_flow_manual_journals
"""
from alembic import op

revision = "0017_pos_sales_trigger_dedup"
down_revision = "0016_cash_flow_manual_journals"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("DROP TRIGGER IF EXISTS trg_record_sales_clean ON public.transactions")
    op.execute("DROP TRIGGER IF EXISTS trg_sales_to_ledger ON public.transactions")
    op.execute("DROP TRIGGER IF EXISTS trigger_record_sales_ledger ON public.transactions")
    op.execute("DROP TRIGGER IF EXISTS trigger_record_purchase ON public.purchases")


def downgrade():
    raise RuntimeError(
        "Downgrade dilakukan manual; trigger lama berpotensi menggandakan jurnal"
    )
