"""Queue reset period setting on app_profile

Revision ID: 0015_queue_reset_period
Revises: 0014_client_request_id
Create Date: 2026-12-02
"""
from pathlib import Path

from alembic import op

revision = "0015_queue_reset_period"
down_revision = "0014_client_request_id"
branch_labels = None
depends_on = None


def upgrade():
    sql_path = (
        Path(__file__).resolve().parents[2]
        / "supabase"
        / "migrate_queue_reset_period.sql"
    )
    op.execute(sql_path.read_text(encoding="utf-8"))


def downgrade():
    raise RuntimeError(
        "Downgrade dilakukan manual agar pengaturan periode reset nomor urut "
        "tidak hilang"
    )
