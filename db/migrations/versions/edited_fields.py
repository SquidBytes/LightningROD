"""Add edited_fields to charging sessions and trips: the fields the user set.

Sessions edited before this ran left two traces, a manual cost and manual
charger values; those are marked here. The time is stored so later checks
can tell which sessions are older than edit tracking.

Revision ID: edited_fields
Revises: rename_charge_regenerated
Create Date: 2026-12-12
"""
from __future__ import annotations

from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

from db.types import JSONStorage

revision = "edited_fields"
down_revision = "rename_charge_regenerated"
branch_labels = None
depends_on = None

TABLES = ("ev_charging_session", "ev_trip_metrics")
EDIT_TRACKING_KEY = "edit_tracking_started_at"
CHARGER_FIELDS = (
    "evse_voltage",
    "evse_amperage",
    "evse_kw",
    "evse_energy_kwh",
    "evse_max_power_kw",
    "charger_rated_kw",
)

_sessions = sa.table(
    "ev_charging_session",
    sa.column("id", sa.Integer),
    sa.column("cost_source", sa.String),
    sa.column("evse_source", sa.String),
    *(sa.column(name, sa.Float) for name in CHARGER_FIELDS),
    sa.column("edited_fields", JSONStorage),
)
_settings = sa.table(
    "app_settings", sa.column("key", sa.String), sa.column("value", sa.Text)
)


def mark_manual_traces(conn) -> None:
    """Mark the cost and the filled charger fields a session's manual traces prove."""
    rows = conn.execute(
        sa.select(_sessions).where(
            sa.or_(_sessions.c.cost_source == "manual", _sessions.c.evse_source == "manual")
        )
    ).mappings().all()
    for row in rows:
        fields = ["cost"] if row["cost_source"] == "manual" else []
        if row["evse_source"] == "manual":
            fields += [name for name in CHARGER_FIELDS if row[name] is not None]
        conn.execute(
            _sessions.update().where(_sessions.c.id == row["id"]).values(edited_fields=sorted(fields))
        )


def upgrade() -> None:
    for table in TABLES:
        op.add_column(
            table,
            sa.Column("edited_fields", JSONStorage(), nullable=False, server_default=sa.text("'[]'")),
        )
    conn = op.get_bind()
    mark_manual_traces(conn)
    conn.execute(
        _settings.insert().values(key=EDIT_TRACKING_KEY, value=datetime.now(UTC).isoformat())
    )


def downgrade() -> None:
    op.get_bind().execute(_settings.delete().where(_settings.c.key == EDIT_TRACKING_KEY))
    for table in TABLES:
        op.drop_column(table, "edited_fields")
