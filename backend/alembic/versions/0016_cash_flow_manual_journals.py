"""Include manual general journal entries in cash flow statement.

Revision ID: 0016_cash_flow_manual_journals
Revises: 0015_queue_reset_period
"""
from pathlib import Path

from alembic import op

revision = "0016_cash_flow_manual_journals"
down_revision = "0015_queue_reset_period"
branch_labels = None
depends_on = None


def upgrade():
    sql_path = (
        Path(__file__).resolve().parents[2]
        / "supabase"
        / "migrate_cash_flow_manual_journals.sql"
    )
    op.execute(sql_path.read_text(encoding="utf-8"))


def downgrade():
    raise RuntimeError(
        "Downgrade dilakukan manual; restorasi view arus kas tidak otomatis"
    )
