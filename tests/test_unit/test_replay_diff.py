"""Replay-and-diff harness: archived events land in a scratch database, live stays untouched."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from db.models.battery_status import EVBatteryStatus
from db.models.charging_session import EVChargingSession
from db.models.location import EVLocation
from db.models.raw_event import HARawEvent
from db.models.trip_metrics import EVTripMetrics
from db.models.vehicle import EVVehicle
from db.models.vehicle_status import EVVehicleStatus
from scripts import replay_diff
from tests.conftest import TEST_DB_URL, FixedSessionFactory, _attach_sqlite_pragmas
from tests.factories.raw_events import IMPERIAL_UNIT_SYSTEM, METRIC_UNIT_SYSTEM
from tests.test_ha_fordpass.states import (
    ACTUAL,
    charge_log_state,
    entity_id,
    events_state,
    metrics_state,
)
from web.services.ingestion.raw_archive import state_text
from web.services.pipeline.context import IngestContext
from web.services.repair.replay_core import (
    ArchivedEvent,
    ReplayFailure,
    ReplayStats,
    replay_archive,
    replay_events,
)
from web.util.timestamps import utc

pytestmark = pytest.mark.unit

VIN = "TESTVIN001"
TS = datetime(2026, 4, 19, 12, 0, tzinfo=UTC)
WINDOW = (TS - timedelta(hours=2), TS + timedelta(hours=1))
KEY_ON = TS - timedelta(minutes=60)
KEY_OFF = TS - timedelta(minutes=30)
CHARGE_START = TS - timedelta(minutes=20)
COUNTED = (
    EVBatteryStatus,
    EVVehicleStatus,
    EVLocation,
    EVTripMetrics,
    EVChargingSession,
    HARawEvent,
)


async def _counts(db: AsyncSession) -> dict[str, int]:
    return {
        model.__tablename__: await db.scalar(select(func.count()).select_from(model))
        for model in COUNTED
    }


async def _archive(
    db: AsyncSession, slug: str, state: dict, unit_system: dict | None = METRIC_UNIT_SYSTEM
) -> None:
    """Store a state in the archive, at the time Home Assistant sent it, without ingesting it."""
    db.add(
        HARawEvent(
            entity_id=entity_id(slug, VIN),
            device_id=VIN,
            slug=slug,
            state=state_text(state),
            payload=state,
            ha_unit_system=unit_system,
            recorded_at=datetime.fromisoformat(state["last_updated"]),
            config_id=1,
            source_system="ha_fordpass",
        )
    )
    await db.flush()


def _fix(lat: float) -> dict:
    return {**ACTUAL, "location": {"lat": lat, "lon": 20.0, "alt": 5.0}}


async def _archive_drive(db: AsyncSession) -> None:
    """One drive, 19 km and 7.5 kWh, with a measured fix in each of its three metrics states."""
    for at, ignition, odometer, kwh, lat in (
        (KEY_ON - timedelta(minutes=10), "OFF", 1000.0, 80.0, 10.0),
        (KEY_ON, "ON", 1000.0, 80.0, 10.0),
        (KEY_OFF, "OFF", 1019.0, 72.5, 10.2),
    ):
        state = metrics_state(
            at, ignition, odometer, xevBatteryEnergyRemaining=kwh, position=_fix(lat)
        )
        await _archive(db, "metrics", state)


async def _archive_three_entities(db: AsyncSession) -> None:
    """The drive, Ford's record of it, and the charge that followed."""
    await _archive_drive(db)
    await _archive(db, "events", events_state(KEY_OFF, distance=19.4, duration=1795, energy_wh=7500))
    await _archive(db, "energytransferlogentry", charge_log_state(CHARGE_START, hours=0.25))


def _scratch_url(tmp_path) -> str:
    return f"sqlite+aiosqlite:///{tmp_path / 'scratch.db'}"


async def _replay_into_scratch(db_session, tmp_path, **kwargs):
    """Replay the test session's archive into a SQLite scratch database and read it back."""
    engine = await replay_diff.prepare_scratch(_scratch_url(tmp_path), TEST_DB_URL)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as scratch:
            stats = await replay_archive(FixedSessionFactory(db_session), scratch, **kwargs)
            await scratch.commit()
        async with AsyncSession(engine) as scratch:
            counts = await _counts(scratch)
            trips = (await scratch.execute(select(EVTripMetrics))).scalars().all()
            vehicle = (
                await scratch.execute(select(EVVehicleStatus).order_by(EVVehicleStatus.recorded_at))
            ).scalars().all()
    finally:
        await engine.dispose()
    return stats, counts, trips, vehicle


@pytest.mark.db
async def test_a_drive_in_the_live_archive_is_one_trip_in_scratch(db_session, tmp_path):
    """The scratch database folds the trip from its own copy of the archived samples."""
    await _archive_three_entities(db_session)
    before = await _counts(db_session)

    stats, scratch_counts, trips, _ = await _replay_into_scratch(
        db_session, tmp_path, since=WINDOW[0], until=WINDOW[1], copy_archive=True
    )

    assert stats == ReplayStats(replayed=5)
    assert scratch_counts == {
        "ev_trip_metrics": 1,
        # One row per metrics reading time.
        "ev_battery_status": 3,
        "ev_vehicle_status": 3,
        "ev_charging_session": 1,
        "ev_location": 3,
        "ha_raw_events": 5,
    }
    [trip] = trips
    assert float(trip.distance) == pytest.approx(19.4)
    assert float(trip.odometer_end) == pytest.approx(1019.0)
    assert float(trip.cabin_temp) == pytest.approx(21.0)
    assert await _counts(db_session) == before
    assert before == {**dict.fromkeys(before, 0), "ha_raw_events": 5}


@pytest.mark.db
async def test_without_a_copy_of_the_archive_scratch_folds_no_trip(db_session, tmp_path):
    await _archive_three_entities(db_session)

    stats, scratch_counts, _, _ = await _replay_into_scratch(db_session, tmp_path)

    assert stats == ReplayStats(replayed=5)
    assert scratch_counts["ev_trip_metrics"] == 0
    assert scratch_counts["ha_raw_events"] == 0
    assert scratch_counts["ev_charging_session"] == 1


@pytest.mark.db
async def test_the_same_reading_twice_is_one_row_in_sqlite_scratch(db_session, tmp_path):
    """SQLite hands datetimes back naive; the status and position writers must still match them."""
    await _archive_drive(db_session)
    again = metrics_state(
        KEY_OFF, "OFF", 1019.0, xevBatteryEnergyRemaining=72.5, position=_fix(10.2)
    )
    again["last_updated"] = (KEY_OFF + timedelta(minutes=5)).isoformat()
    await _archive(db_session, "metrics", again)

    stats, scratch_counts, _, vehicle = await _replay_into_scratch(db_session, tmp_path)

    assert stats == ReplayStats(replayed=4)
    assert scratch_counts["ev_vehicle_status"] == 3
    assert scratch_counts["ev_battery_status"] == 3
    assert scratch_counts["ev_location"] == 3
    assert [float(v.odometer) for v in vehicle] == [1000.0, 1000.0, 1019.0]
    assert vehicle[-1].ignition_status == "OFF"


@pytest.mark.db
async def test_failures_are_counted_per_slug_without_the_device_id(db_session, caplog):
    async def _raise(event: ArchivedEvent, ctx: IngestContext, db) -> None:
        raise ValueError(f"bad state on {event.entity_id}")

    events = [
        ArchivedEvent(TS, entity_id(slug, VIN), {}, {"unit_system": METRIC_UNIT_SYSTEM})
        for slug in ("metrics", "metrics", "events")
    ]
    with caplog.at_level(logging.ERROR, logger="lightningrod.repair.replay_core"):
        stats = await replay_events(events, db_session, dispatch=_raise)

    assert stats.errors == 3
    assert stats.failures == [
        ReplayFailure("metrics", "ValueError", 2, "ValueError: bad state on sensor.fordpass_…N001_metrics"),
        ReplayFailure("events", "ValueError", 1, "ValueError: bad state on sensor.fordpass_…N001_events"),
    ]
    assert VIN not in caplog.text
    assert "metrics failed for …N001" in caplog.text

    report = replay_diff.RunReport(
        since="", until="", devices=[], scratch_url="", tolerance=0.01, replay=stats, tables=[]
    )
    text = replay_diff.render_text(report, examples=5)
    assert "error       metrics ValueError x2: ValueError: bad state" in text
    assert VIN not in text
    assert json.loads(report.to_json())["replay"]["failures"][1]["slug"] == "events"


@pytest.mark.db
async def test_metrics_without_a_unit_system_are_replayed(db_session):
    """Ford's metrics are SI whatever Home Assistant is set to, so they need no unit system."""
    state = metrics_state(TS, "OFF", 1019.0, xevBatteryRange=260.0)
    await _archive(db_session, "metrics", state, unit_system=None)

    stats = await replay_archive(FixedSessionFactory(db_session), db_session)

    assert stats == ReplayStats(replayed=1)
    battery = (await db_session.execute(select(EVBatteryStatus))).scalar_one()
    assert float(battery.hv_battery_range) == pytest.approx(260.0)
    assert utc(battery.recorded_at) == TS


async def _replayed_session(db_session, fallback: dict | None) -> EVChargingSession:
    stats = await replay_archive(
        FixedSessionFactory(db_session),
        db_session,
        fallback_config={"unit_system": fallback} if fallback else None,
    )
    assert stats == ReplayStats(replayed=1)
    return (await db_session.execute(select(EVChargingSession))).scalar_one()


@pytest.mark.db
async def test_a_charge_log_is_read_under_the_unit_system_archived_with_it(db_session):
    """64 mi archived on an imperial install is 103 km, even if the fallback says metric."""
    log = charge_log_state(CHARGE_START, distance_added=64)
    await _archive(db_session, "energytransferlogentry", log, IMPERIAL_UNIT_SYSTEM)

    session = await _replayed_session(db_session, METRIC_UNIT_SYSTEM)

    assert float(session.distance_added) == pytest.approx(103.0, abs=0.05)


@pytest.mark.db
async def test_a_charge_log_archived_without_units_takes_the_fallback(db_session):
    log = charge_log_state(CHARGE_START, distance_added=64)
    await _archive(db_session, "energytransferlogentry", log, unit_system=None)

    session = await _replayed_session(db_session, IMPERIAL_UNIT_SYSTEM)

    assert float(session.distance_added) == pytest.approx(103.0, abs=0.05)


@pytest.mark.db
async def test_with_no_unit_system_only_the_distance_added_is_dropped(db_session):
    log = charge_log_state(CHARGE_START, distance_added=64, energy=30.0)
    await _archive(db_session, "energytransferlogentry", log, unit_system=None)

    session = await _replayed_session(db_session, None)

    assert session.distance_added is None
    assert float(session.energy_kwh) == pytest.approx(30.0)
    assert utc(session.session_start_utc) == CHARGE_START


@pytest.mark.db
async def test_run_reports_scratch_only_rows_without_full_device_id(tmp_path):
    """End to end on committed rows: live has only the archive, so every derived row is scratch-only."""
    engine = create_async_engine(TEST_DB_URL)
    _attach_sqlite_pragmas(engine)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    # Delivered inside the window, but the charge began before it.
    early = charge_log_state(
        WINDOW[0] - timedelta(hours=4), hours=2, sent=WINDOW[0] + timedelta(minutes=5)
    )
    try:
        async with sessions() as db:
            await _archive_three_entities(db)
            await _archive(db, "energytransferlogentry", early)
            await db.commit()
            before = await _counts(db)

        report = await replay_diff.run(
            live_url=TEST_DB_URL,
            scratch_url=_scratch_url(tmp_path),
            since=WINDOW[0],
            until=WINDOW[1],
            device=VIN,
            tolerance=0.01,
        )

        async with sessions() as db:
            assert await _counts(db) == before
    finally:
        async with sessions() as db:
            for model in (HARawEvent, EVVehicle):
                await db.execute(delete(model).where(model.device_id == VIN))
            await db.commit()
        await engine.dispose()

    by_table = {t.table: t for t in report.tables}
    assert not report.identical
    assert report.replay.errors == 0
    assert by_table["ev_trip_metrics"].scratch_count == 1
    assert by_table["ev_trip_metrics"].live_count == 0
    # Both sides are held to the window: the charge that began before it is not counted.
    assert by_table["ev_charging_session"].scratch_count == 1
    assert len(by_table["ev_charging_session"].scratch_only) == 1
    assert by_table["ev_vehicle_status"].scratch_count == 3
    assert by_table["ev_location"].scratch_count == 3
    assert report.devices == ["…N001"]

    text = replay_diff.render_text(report, examples=5)
    assert VIN not in text
    assert "…N001" in text
    assert "ev_battery_status" in text and "scratch-only" in text
    data = json.loads(report.to_json())
    assert data["identical"] is False
    assert data["replay"]["replayed"] == 6
    assert data["replay"]["failures"] == []
    assert VIN not in report.to_json()


def test_scratch_url_must_differ_from_live(tmp_path):
    live = f"sqlite+aiosqlite:///{tmp_path / 'live.db'}"
    with pytest.raises(SystemExit):
        replay_diff.assert_scratch_is_not_live(live, live)
    assert replay_diff.same_database(
        "postgresql+asyncpg://a:b@db:5432/lr", "postgresql+asyncpg://x:y@db:5432/lr"
    )
    assert not replay_diff.same_database(
        "postgresql+asyncpg://a:b@db:5432/lr", "postgresql+asyncpg://a:b@db:5432/other"
    )
    replay_diff.assert_scratch_is_not_live(
        f"sqlite+aiosqlite:///{tmp_path / 's.db'}", live
    )


def test_parse_since_and_tolerance():
    now = datetime(2026, 11, 7, tzinfo=UTC)
    assert replay_diff.parse_since("7d", now=now) == now - timedelta(days=7)
    assert replay_diff.parse_since("36h", now=now) == now - timedelta(hours=36)
    assert replay_diff.parse_since("2026-11-01", now=now) == datetime(
        2026, 11, 1, tzinfo=UTC
    )
    assert replay_diff.values_equal(1.004, 1.0, 0.01)
    assert not replay_diff.values_equal(1.02, 1.0, 0.01)
    assert replay_diff.values_equal(None, None, 0.01)
    assert not replay_diff.values_equal(None, 0.0, 0.01)
