"""The edited-fields migration marks what a session's manual traces prove."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

import pytest
from sqlalchemy import select

from db.migrations.versions.edited_fields import EDIT_TRACKING_KEY, mark_manual_traces
from db.models.charging_session import EVChargingSession
from tests.factories.sessions import ChargingSessionFactory
from web.queries.settings import get_app_setting

pytestmark = [pytest.mark.unit, pytest.mark.db]


async def test_manual_cost_and_filled_charger_fields_are_marked(db_session):
    both = await ChargingSessionFactory.create(
        db_session, cost=Decimal("5.00"), cost_source="manual",
        evse_source="manual", evse_voltage=240.0, evse_kw=11.0, charger_rated_kw=11.5,
    )
    cost_only = await ChargingSessionFactory.create(
        db_session, cost_source="manual", evse_source="stall_default", evse_voltage=240.0
    )
    neither = await ChargingSessionFactory.create(
        db_session, cost_source="calculated", evse_source="estimated", evse_kw=7.0
    )
    ids = [both.id, cost_only.id, neither.id]

    await db_session.run_sync(lambda s: mark_manual_traces(s.connection()))
    db_session.expire_all()

    marked = dict(
        (await db_session.execute(
            select(EVChargingSession.id, EVChargingSession.edited_fields).where(
                EVChargingSession.id.in_(ids)
            )
        )).all()
    )
    assert [marked[i] for i in ids] == [
        ["charger_rated_kw", "cost", "evse_kw", "evse_voltage"],
        ["cost"],
        [],
    ]


async def test_the_time_edit_tracking_began_is_stored(db_session):
    began = await get_app_setting(db_session, EDIT_TRACKING_KEY)

    assert datetime.fromisoformat(began).tzinfo is not None
