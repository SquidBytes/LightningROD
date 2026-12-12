"""One row per charge and per drive, however often Home Assistant delivers it."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from db.models.charging_session import EVChargingSession
from db.models.trip_metrics import EVTripMetrics
from tests.factories.sessions import ChargingSessionFactory
from tests.test_ha_fordpass.states import (
    DEVICE,
    IMPERIAL,
    deliver,
    entity_id,
    events_state,
    metrics_state,
)
from tests.test_ha_sim.simulator import make_charging_session_event
from web.services.pipeline.trips import compute_trip_id
from web.services.sources.ford.ha_fordpass import adapter
from web.util.timestamps import utc

pytestmark = [pytest.mark.ha_sim, pytest.mark.db]

START = datetime(2026, 4, 1, 12, 0, tzinfo=UTC)
KEY_OFF = datetime(2026, 4, 28, 10, 0, tzinfo=UTC)


async def _rows(db, model):
    return (
        await db.execute(select(model).where(model.device_id == DEVICE).order_by(model.id))
    ).scalars().all()


async def _charge(db, start: datetime, energy_kwh: float) -> None:
    charge_log, state = make_charging_session_event(
        device_id=DEVICE, energy_kwh=energy_kwh, start=start
    )
    await adapter.ingest_event(charge_log, state, IMPERIAL, db)


async def _drive(db, key_off: datetime, odometer: float = 5000.0) -> None:
    """Parked, switched on, then off 25 minutes and 24 km later, having used 7.2 kWh."""
    for minutes, ignition, km, energy in (
        (-30, "OFF", 0.0, 80.0),
        (-25, "ON", 0.0, 80.0),
        (0, "OFF", 24.0, 72.8),
    ):
        state = metrics_state(
            key_off + timedelta(minutes=minutes), ignition, odometer + km,
            xevBatteryEnergyRemaining=energy,
        )
        await deliver(db, "metrics", state, IMPERIAL)


def _record(key_off: datetime, **values) -> dict:
    """Ford's record of the drive `_drive` makes, sent two seconds after key-off."""
    values = {"distance": 24.9, "energy_wh": 7300, "duration": 1500, **values}
    return events_state(key_off, sent=key_off + timedelta(seconds=2), **values)


# --- charge sessions -----------------------------------------------------------


async def test_the_same_charge_log_delivered_twice_is_one_session(db_session):
    for _ in range(2):
        await _charge(db_session, START, 32.5)

    (session,) = await _rows(db_session, EVChargingSession)
    assert (session.energy_kwh, utc(session.session_start_utc)) == (32.5, START)


async def test_a_log_within_30_minutes_and_10_percent_energy_is_the_same_session(db_session):
    await _charge(db_session, START, 40.0)

    await _charge(db_session, START + timedelta(minutes=20), 41.5)

    assert len(await _rows(db_session, EVChargingSession)) == 1


async def test_a_log_starting_hours_later_is_a_second_session(db_session):
    await _charge(db_session, START, 40.0)

    await _charge(db_session, START + timedelta(hours=3), 40.0)

    assert len(await _rows(db_session, EVChargingSession)) == 2


async def test_a_log_with_very_different_energy_is_a_second_session(db_session):
    await _charge(db_session, START, 10.0)

    await _charge(db_session, START + timedelta(minutes=5), 25.0)

    assert len(await _rows(db_session, EVChargingSession)) == 2


async def test_a_log_that_repeats_a_manual_session_is_stored_beside_it_and_flagged(db_session):
    manual = await ChargingSessionFactory.create(
        db_session, device_id=DEVICE, session_start_utc=START, energy_kwh=30.0,
        source_system="manual",
    )

    await _charge(db_session, START + timedelta(minutes=10), 30.5)

    kept, flagged = await _rows(db_session, EVChargingSession)
    assert (kept.id, kept.source_system, kept.energy_kwh) == (manual.id, "manual", 30.0)
    assert (utc(kept.session_start_utc), kept.needs_review) == (START, False)
    assert flagged.source_system == "ha_fordpass"
    assert (flagged.duplicate_of_id, flagged.needs_review, flagged.review_type) == (
        manual.id, True, "duplicate",
    )


# --- trips ---------------------------------------------------------------------


async def test_fords_record_joins_the_drive_folded_from_metrics(db_session):
    await _drive(db_session, KEY_OFF)
    (folded,) = await _rows(db_session, EVTripMetrics)
    assert (folded.distance, folded.energy_consumed, folded.duration) == (24.0, 7.2, 1500)

    await deliver(db_session, "events", _record(KEY_OFF + timedelta(seconds=40)), IMPERIAL)

    (trip,) = await _rows(db_session, EVTripMetrics)
    assert (trip.distance, trip.energy_consumed, trip.duration) == (24.9, 7.3, 1500)
    # Ignition-off stays the end; the record arrived 40 s after it.
    assert utc(trip.end_time) == KEY_OFF
    assert (trip.ambient_temp, trip.cabin_temp, trip.outside_air_temp) == (23, 21, 24)
    assert (trip.odometer_start, trip.odometer_end) == (5000.0, 5024.0)


async def test_fords_record_delivered_twice_changes_nothing_more(db_session):
    await _drive(db_session, KEY_OFF)
    record = _record(KEY_OFF)

    await deliver(db_session, "events", record, IMPERIAL)
    await adapter.ingest_event(entity_id("events"), record, IMPERIAL, db_session)

    (trip,) = await _rows(db_session, EVTripMetrics)
    assert trip.trip_id == compute_trip_id(DEVICE, "2026-04-28T10:00:00Z")
    assert (trip.distance, trip.energy_consumed) == (24.9, 7.3)


async def test_the_switch_off_delivered_again_keeps_fords_values(db_session):
    await _drive(db_session, KEY_OFF)
    await deliver(db_session, "events", _record(KEY_OFF), IMPERIAL)

    await adapter.ingest_event(
        entity_id("metrics"),
        metrics_state(KEY_OFF, "OFF", 5024.0, xevBatteryEnergyRemaining=72.8),
        IMPERIAL, db_session,
    )

    (trip,) = await _rows(db_session, EVTripMetrics)
    assert (trip.distance, trip.energy_consumed) == (24.9, 7.3)


async def test_a_record_for_a_different_drive_is_dropped(db_session):
    await _drive(db_session, KEY_OFF)

    stale = _record(KEY_OFF - timedelta(days=3), distance=61.0, energy_wh=18000, duration=3600)
    stale["last_updated"] = (KEY_OFF + timedelta(seconds=2)).isoformat()
    await deliver(db_session, "events", stale, IMPERIAL)

    (trip,) = await _rows(db_session, EVTripMetrics)
    assert (trip.distance, trip.energy_consumed, utc(trip.end_time)) == (24.0, 7.2, KEY_OFF)


async def test_two_drives_are_two_trips(db_session):
    await _drive(db_session, KEY_OFF)
    await _drive(db_session, KEY_OFF + timedelta(hours=2), odometer=5024.0)

    first, second = await _rows(db_session, EVTripMetrics)
    assert (first.odometer_end, second.odometer_start) == (5024.0, 5024.0)
    assert utc(second.end_time) - utc(first.end_time) == timedelta(hours=2)


async def test_two_trips_cannot_share_a_trip_id(db_session):
    trip_id = compute_trip_id(DEVICE, "2026-04-28T10:00:00Z")
    for minute in (0, 5):
        db_session.add(EVTripMetrics(
            trip_id=trip_id, device_id=DEVICE, end_time=KEY_OFF + timedelta(minutes=minute),
        ))

    with pytest.raises(IntegrityError):
        await db_session.flush()
    await db_session.rollback()
