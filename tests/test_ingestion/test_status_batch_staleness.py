"""Status rows are dated when the vehicle took the reading, not when it reached us.

The connect-time catch-up sweep re-sends every entity's current state, and a
parked car's states can be many hours old.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from db.models.battery_status import EVBatteryStatus
from db.models.vehicle_status import EVVehicleStatus
from tests.conftest import FixedSessionFactory
from tests.test_ha_fordpass.states import DEVICE, entity_id, metrics_state
from web.services.ingestion.ha_websocket import HAWebSocketRuntime
from web.util.timestamps import utc

pytestmark = [pytest.mark.ha_sim, pytest.mark.db]


@pytest.fixture
def runtime(monkeypatch, db_session):
    """A runtime whose sessions, and the archive's, are the test session."""
    import db.engine as db_engine
    import web.services.ingestion.raw_archive as archive_module

    factory = FixedSessionFactory(db_session)
    monkeypatch.setattr(db_engine, "AsyncSessionLocal", factory)
    monkeypatch.setattr(archive_module, "AsyncSessionLocal", factory)
    archive_module.raw_archive.reset()
    yield HAWebSocketRuntime(1, "ws://unused", "token")
    archive_module.raw_archive.reset()


async def _status_rows(db, model):
    return (await db.execute(select(model).where(model.device_id == DEVICE))).scalars().all()


def _parked_state(read_at: datetime, sent: datetime) -> dict:
    state = metrics_state(read_at, "OFF", 42123.0)
    state["last_updated"] = sent.isoformat()
    return state


async def test_stale_snapshot_state_keeps_its_own_timestamp(runtime, db_session):
    """A reading taken six hours ago belongs six hours ago on the timeline."""
    now = datetime.now(UTC).replace(microsecond=0)
    six_hours_ago = now - timedelta(hours=6)

    await runtime._dispatch(entity_id("metrics"), _parked_state(six_hours_ago, sent=now))

    (vehicle,) = await _status_rows(db_session, EVVehicleStatus)
    (battery,) = await _status_rows(db_session, EVBatteryStatus)
    assert (utc(vehicle.recorded_at), utc(battery.recorded_at)) == (six_hours_ago, six_hours_ago)
    assert (vehicle.odometer, vehicle.ignition_status) == (42123.0, "OFF")


async def test_the_same_stale_state_swept_on_two_reconnects_is_one_row(runtime, db_session):
    now = datetime.now(UTC).replace(microsecond=0)
    six_hours_ago = now - timedelta(hours=6)

    for sent in (now, now + timedelta(minutes=5)):
        await runtime._dispatch(entity_id("metrics"), _parked_state(six_hours_ago, sent=sent))

    for model in (EVVehicleStatus, EVBatteryStatus):
        assert len(await _status_rows(db_session, model)) == 1
