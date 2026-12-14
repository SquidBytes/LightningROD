"""Add energy_transfer_log_id to charging sessions: Ford's id for the log entry.

Revision ID: energy_transfer_log_id
Revises: edited_fields
Create Date: 2026-12-14
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "energy_transfer_log_id"
down_revision = "edited_fields"
branch_labels = None
depends_on = None

TABLE = "ev_charging_session"
INDEX = "idx_ev_charging_session_energy_transfer_log_id"


def upgrade() -> None:
    op.add_column(TABLE, sa.Column("energy_transfer_log_id", sa.String(), nullable=True))
    op.create_index(INDEX, TABLE, ["energy_transfer_log_id"])


def downgrade() -> None:
    op.drop_index(INDEX, table_name=TABLE)
    op.drop_column(TABLE, "energy_transfer_log_id")
