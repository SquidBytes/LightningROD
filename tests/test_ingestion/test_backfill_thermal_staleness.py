"""A backfilled charging session takes the temperatures of its own day, or none.

Ford's charge log carries no temperature, so the session writer looks one up
in the status rows nearest each end of the charge. `backfill_history` replays
weeks-old log entries through the same path as a live one.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from db.models.charging_session import EVChargingSession
from tests.conftest import FixedSessionFactory
from tests.test_ha_fordpass.states import (
    DEVICE,
    METRIC,
    charge_log_state,
    entity_id,
    metrics_state,
)
from web.services.ingestion.ha_websocket import HAWebSocketRuntime
from web.util.timestamps import utc

pytestmark = [pytest.mark.ha_sim, pytest.mark.db]

# What the vehicle reads right now: 30 degC outside and a 28 degC pack.
NOW_AMBIENT_C = 30.0
NOW_BATTERY_C = 28.0


@pytest.fixture
def runtime(monkeypatch, db_session):
    """A connected runtime whose sessions, and the archive's, are the test session."""
    import db.engine as db_engine
    import web.services.ingestion.raw_archive as archive_module

    factory = FixedSessionFactory(db_session)
    monkeypatch.setattr(db_engine, "AsyncSessionLocal", factory)
    monkeypatch.setattr(archive_module, "AsyncSessionLocal", factory)
    archive_module.raw_archive.reset()

    rt = HAWebSocketRuntime(1, "ws://unused", "token")
    rt.detected_vin = DEVICE
    rt._ha_config = {"unit_system": METRIC.unit_system}
    yield rt
    archive_module.raw_archive.reset()


async def _read_now(runtime, at: datetime) -> None:
    """The vehicle reports today's temperatures."""
    state = metrics_state(
        at, "OFF", 42123.0, xevBatteryTemperature=NOW_BATTERY_C, outsideTemperature=NOW_AMBIENT_C,
    )
    await runtime._dispatch(entity_id("metrics"), state)


async def _backfilled_session(runtime, monkeypatch, db_session, start: datetime):
    """Run `backfill_history` over one charge log entry that started at `start`."""
    log_entity = entity_id("energytransferlogentry")
    state = charge_log_state(start)

    async def _history(requested_entity_id, _start_iso):
        return [state] if requested_entity_id == log_entity else []

    async def _no_gas_sensors():
        return []

    monkeypatch.setattr(runtime, "_fetch_entity_history", _history)
    monkeypatch.setattr(runtime, "_load_gas_sensor_entity_ids", _no_gas_sensors)

    result = await runtime.backfill_history(days=30)
    assert result["sessions"] == {"processed": 1, "errors": 0}

    return (
        await db_session.execute(
            select(EVChargingSession).where(EVChargingSession.device_id == DEVICE)
        )
    ).scalar_one()


async def test_backfilled_session_is_not_given_todays_temperature(
    runtime, monkeypatch, db_session
):
    """Nothing read that day says how warm it was, so the session says nothing either."""
    now = datetime.now(UTC).replace(microsecond=0)
    three_weeks_ago = now - timedelta(days=21)
    await _read_now(runtime, now)

    session = await _backfilled_session(runtime, monkeypatch, db_session, three_weeks_ago)

    assert utc(session.session_start_utc) == three_weeks_ago
    assert (session.ambient_temp_start, session.ambient_temp_end) == (None, None)
    assert (session.battery_temp_start, session.battery_temp_end) == (None, None)


async def test_a_session_that_just_ended_takes_the_temperature_read_as_it_ended(
    runtime, monkeypatch, db_session
):
    """The control: a reading taken at the end of the charge is the right one."""
    now = datetime.now(UTC).replace(microsecond=0)
    two_hours_ago = now - timedelta(hours=2)
    await _read_now(runtime, now)

    session = await _backfilled_session(runtime, monkeypatch, db_session, two_hours_ago)

    assert (session.ambient_temp_end, session.battery_temp_end) == (NOW_AMBIENT_C, NOW_BATTERY_C)
    assert (session.ambient_temp_start, session.battery_temp_start) == (None, None)
