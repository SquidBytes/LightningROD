"""Add is_source_record to charging sessions: whether the source's own record wrote it.

Until now every Home Assistant session came from Ford's charge log, and a
FordConnect session the log was merged into took Home Assistant's label.

Revision ID: session_is_source_record
Revises: energy_transfer_log_id
Create Date: 2026-12-14
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "session_is_source_record"
down_revision = "energy_transfer_log_id"
branch_labels = None
depends_on = None

TABLE = "ev_charging_session"

_sessions = sa.table(
    TABLE, sa.column("source_system", sa.String), sa.column("is_source_record", sa.Boolean)
)


def upgrade() -> None:
    op.add_column(
        TABLE,
        sa.Column("is_source_record", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.get_bind().execute(
        _sessions.update()
        .where(_sessions.c.source_system == "ha_fordpass")
        .values(is_source_record=True)
    )


def downgrade() -> None:
    op.drop_column(TABLE, "is_source_record")
