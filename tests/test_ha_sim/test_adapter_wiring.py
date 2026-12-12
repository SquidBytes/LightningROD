"""The fordpass adapter from a Home Assistant state to the rows it writes.

Home Assistant here is set to miles and Fahrenheit throughout: `metrics`
and `events` carry Ford's SI values whatever it is set to.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from db.models.battery_status import EVBatteryStatus
from db.models.trip_metrics import EVTripMetrics
from tests.test_ha_fordpass.states import (
    DEVICE,
    IMPERIAL,
    deliver,
    events_state,
    metrics_state,
)
from web.util.timestamps import utc

pytestmark = [pytest.mark.ha_sim, pytest.mark.db]

READ_AT = datetime(2026, 4, 19, 12, 0, tzinfo=UTC)
KEY_OFF = datetime(2026, 10, 16, 21, 33, 59, tzinfo=UTC)


async def _rows(db, model):
    return (
        await db.execute(select(model).where(model.device_id == DEVICE).order_by(model.id))
    ).scalars().all()


async def _drive(db, key_off: datetime, *, sent: datetime | None = None) -> None:
    """Parked, switched on, then off 30 minutes and 19 km later; `sent` delays the last state."""
    for minutes, ignition, odometer, energy in (
        (-35, "OFF", 5000.0, 80.0),
        (-30, "ON", 5000.0, 80.0),
        (0, "OFF", 5019.0, 72.4),
    ):
        state = metrics_state(
            key_off + timedelta(minutes=minutes), ignition, odometer,
            xevBatteryEnergyRemaining=energy,
        )
        if sent is not None and minutes == 0:
            state["last_updated"] = sent.isoformat()
        await deliver(db, "metrics", state, IMPERIAL)


async def test_metrics_state_writes_a_battery_row_in_metric_units(db_session):
    state = metrics_state(
        READ_AT, "OFF", 5000.0,
        xevBatteryRange=260, xevBatteryMaximumRange=418, xevBatteryCapacity=131000,
    )

    await deliver(db_session, "metrics", state, IMPERIAL)

    (battery,) = await _rows(db_session, EVBatteryStatus)
    assert (battery.hv_battery_range, battery.hv_battery_max_range) == (260, 418)
    assert battery.hv_battery_capacity == 131
    assert battery.ingest_schema_version == 2


async def test_a_metric_refreshed_later_gets_its_own_row(db_session):
    first = metrics_state(READ_AT, "OFF", 5000.0, xevBatteryStateOfCharge=80)
    second = metrics_state(READ_AT, "OFF", 5000.0, xevBatteryStateOfCharge=80)
    later = READ_AT + timedelta(seconds=30)
    second["attributes"]["xevBatteryStateOfCharge"] = {
        "updateTime": later.strftime("%Y-%m-%dT%H:%M:%SZ"), "value": 79,
    }
    second["last_updated"] = later.isoformat()

    for state in (first, second):
        await deliver(db_session, "metrics", state, IMPERIAL)

    rows = await _rows(db_session, EVBatteryStatus)
    assert [(utc(r.recorded_at), r.hv_battery_soc) for r in rows] == [(READ_AT, 80), (later, 79)]


async def test_a_trip_record_on_a_sensor_frozen_for_days_joins_the_drive_at_key_off(db_session):
    """Home Assistant moves last_changed only when the state does; the record has its own time."""
    await _drive(db_session, KEY_OFF - timedelta(seconds=20))
    record = events_state(
        KEY_OFF, sent=KEY_OFF + timedelta(seconds=2), distance=19, energy_wh=7600, duration=1800
    )
    record["last_changed"] = (KEY_OFF - timedelta(days=2)).isoformat()

    await deliver(db_session, "events", record, IMPERIAL)

    (trip,) = await _rows(db_session, EVTripMetrics)
    # Ignition-off, 20 s before the record's own time, stays the end.
    ended = KEY_OFF - timedelta(seconds=20)
    assert (utc(trip.start_time), utc(trip.end_time)) == (ended - timedelta(seconds=1800), ended)
    assert (trip.distance, trip.energy_consumed, trip.cabin_temp) == (19, 7.6, 21)
    assert trip.ingest_schema_version == 2


async def test_a_drive_delivered_hours_late_ends_when_the_ignition_went_off(db_session):
    await _drive(db_session, KEY_OFF, sent=KEY_OFF + timedelta(hours=6))

    (trip,) = await _rows(db_session, EVTripMetrics)
    assert (utc(trip.start_time), utc(trip.end_time)) == (KEY_OFF - timedelta(minutes=30), KEY_OFF)
    assert (trip.distance, trip.energy_consumed) == (19.0, 7.6)
