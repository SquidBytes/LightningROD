"""Ingestion never changes a field the user set, and still refreshes the rest."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from db.models.charging_session import EVChargingSession
from db.models.trip_metrics import EVTripMetrics
from web.services.pipeline.edited import is_edited, mark_edited
from web.services.pipeline.observation import (
    Observation,
    SessionObservation,
    TripObservation,
)
from web.services.pipeline.sessions import upsert_session
from web.services.pipeline.trips import (
    apply_trip_record,
    enrich_newest_trip,
    upsert_trip,
)
from web.util.timestamps import utc

pytestmark = pytest.mark.db

DEVICE = "your_vin_000000002"
TRIP_ID = uuid.UUID("00000000-0000-4000-8000-0000000000ed")
START = datetime(2026, 8, 24, 12, 0, tzinfo=UTC)
END = START + timedelta(minutes=30)


def _trip(source: str = "fcon", trip_id: uuid.UUID = TRIP_ID, **overrides) -> TripObservation:
    values = {
        "start_time": START, "end_time": END, "duration": 1800.0, "distance": 20.0,
        "energy_consumed": 5.0, "charge_regenerated": 3.0,
    }
    return TripObservation(DEVICE, trip_id, {**values, **overrides}, source)


def _charge(source: str = "fcon", *, record: bool = False, **overrides) -> SessionObservation:
    values = {
        "session_start_utc": START, "session_end_utc": END, "energy_kwh": 10.0,
        "start_soc": 40.0, "end_soc": 50.0, "charge_type": "AC",
    }
    return SessionObservation(
        DEVICE, END, {**values, **overrides}, source, None, None, is_source_record=record
    )


async def _the_trip(db) -> EVTripMetrics:
    return (
        await db.execute(select(EVTripMetrics).where(EVTripMetrics.device_id == DEVICE))
    ).scalar_one()


async def _the_session(db) -> EVChargingSession:
    return (
        await db.execute(select(EVChargingSession).where(EVChargingSession.device_id == DEVICE))
    ).scalar_one()


async def _user_sets(db, row, **fields) -> None:
    for field, value in fields.items():
        setattr(row, field, value)
    mark_edited(row, fields)
    await db.flush()


async def test_a_new_row_has_no_edited_fields(db_session):
    await upsert_trip(db_session, _trip())
    await upsert_session(db_session, _charge())

    trip, session = await _the_trip(db_session), await _the_session(db_session)
    assert (trip.edited_fields, session.edited_fields) == ([], [])
    assert not is_edited(trip, "distance")


async def test_a_replayed_trip_leaves_an_edited_field_alone_and_refreshes_the_others(db_session):
    await upsert_trip(db_session, _trip())
    await _user_sets(db_session, await _the_trip(db_session), distance=25.0)

    await upsert_trip(db_session, _trip(distance=20.6, energy_consumed=5.3))

    trip = await _the_trip(db_session)
    assert (trip.distance, trip.energy_consumed) == (25.0, 5.3)


async def test_a_trip_record_leaves_an_edited_field_alone_and_merges_the_others(db_session):
    await upsert_trip(db_session, _trip())
    await _user_sets(db_session, await _the_trip(db_session), energy_consumed=6.0)

    record = _trip("ha_fordpass", uuid.uuid4(), energy_consumed=5.2, duration=1790.0)
    await apply_trip_record(db_session, record)

    trip = await _the_trip(db_session)
    assert (trip.energy_consumed, trip.duration) == (6.0, 1790.0)


async def test_a_trip_record_does_not_recompute_an_edited_start(db_session):
    await upsert_trip(db_session, _trip())
    earlier = START - timedelta(minutes=5)
    await _user_sets(db_session, await _the_trip(db_session), start_time=earlier)

    await apply_trip_record(db_session, _trip("ha_fordpass", uuid.uuid4(), duration=1790.0))

    trip = await _the_trip(db_session)
    assert (utc(trip.start_time), trip.duration) == (earlier, 1790.0)


async def test_a_status_reading_leaves_an_edited_score_alone_and_refreshes_the_others(db_session):
    await upsert_trip(db_session, _trip(speed_score=70.0))
    await _user_sets(db_session, await _the_trip(db_session), charge_regenerated=9.0)

    reading = Observation(
        DEVICE, "ev_trip_metrics", END, {"charge_regenerated": 4.0, "speed_score": 80.0}, "fcon"
    )
    await enrich_newest_trip(db_session, reading)

    trip = await _the_trip(db_session)
    assert (trip.charge_regenerated, trip.speed_score) == (9.0, 80.0)


async def test_a_refolded_charge_leaves_an_edited_field_alone_and_refreshes_the_others(db_session):
    await upsert_session(db_session, _charge())
    await _user_sets(db_session, await _the_session(db_session), energy_kwh=12.0)

    await upsert_session(db_session, _charge(energy_kwh=10.4, end_soc=52.0))

    session = await _the_session(db_session)
    assert (session.energy_kwh, session.end_soc) == (12.0, 52.0)


async def test_a_redelivered_charge_log_leaves_a_cleared_field_empty_and_fills_the_others(
    db_session,
):
    await upsert_session(db_session, _charge("ha_fordpass", record=True))
    await _user_sets(db_session, await _the_session(db_session), charge_type=None)

    await upsert_session(db_session, _charge("ha_fordpass", record=True, distance_added=30.0))

    session = await _the_session(db_session)
    assert (session.charge_type, session.distance_added) == (None, 30.0)


async def test_a_charge_log_leaves_an_edited_field_alone_when_it_merges_into_an_estimate(
    db_session,
):
    await upsert_session(db_session, _charge())
    await _user_sets(db_session, await _the_session(db_session), energy_kwh=10.5)

    await upsert_session(db_session, _charge("ha_fordpass", record=True, start_soc=41.0))

    session = await _the_session(db_session)
    assert (session.energy_kwh, session.start_soc) == (10.5, 41.0)
    assert session.source_system == "ha_fordpass"
