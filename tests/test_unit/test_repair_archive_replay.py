"""ArchiveReplay: window, state fetch, re-derived drives, idempotence, preservation.

The states come from `ha_raw_events`, so nothing here needs a runtime. A drive
is its archived `metrics` states; Ford's `events` record only joins it.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, func, select, text

from db.models.battery_status import EVBatteryStatus
from db.models.raw_event import HARawEvent
from db.models.trip_metrics import EVTripMetrics
from db.models.vehicle_status import EVVehicleStatus
from tests.conftest import FixedSessionFactory
from tests.factories.raw_events import IMPERIAL_UNIT_SYSTEM, METRIC_UNIT_SYSTEM
from tests.factories.trips import TripFactory
from tests.factories.vehicles import VehicleFactory
from tests.test_ha_fordpass.states import entity_id, events_state, metrics_state
from web.queries.settings import get_app_settings_dict, set_app_setting
from web.services.pipeline.context import IngestContext
from web.services.repair import add_skips
from web.services.repair.ops.archive_replay import ArchiveReplay
from web.services.repair.replay_core import ArchivedEvent, replay_events
from web.services.repair.snapshot import serialize_row
from web.util.timestamps import utc

pytestmark = pytest.mark.unit

VIN = "TESTVIN001"
# The archive's oldest trip record, which opens the replay window.
WINDOW = datetime(2026, 4, 18, 9, 0, tzinfo=UTC)
KEY_ON = datetime(2026, 4, 19, 11, 30, tzinfo=UTC)
KEY_OFF = datetime(2026, 4, 19, 12, 0, tzinfo=UTC)


@pytest.fixture
def op(db_session):
    """An ArchiveReplay reading the archive through the test session."""
    return ArchiveReplay(session_factory=FixedSessionFactory(db_session))


async def _archive(
    db, slug: str, state: dict, at: datetime, unit_system: dict | None = METRIC_UNIT_SYSTEM
) -> None:
    """Store a state in the archive without ingesting it."""
    db.add(
        HARawEvent(
            entity_id=entity_id(slug, VIN),
            device_id=VIN,
            slug=slug,
            state=str(state.get("state")),
            payload=state,
            ha_unit_system=unit_system,
            recorded_at=at,
            source_system="ha_fordpass",
        )
    )
    await db.flush()


async def _archive_window(db) -> None:
    """An old trip record with no stored drive: it opens the window and is dropped."""
    await _archive(db, "events", events_state(WINDOW), WINDOW)


async def _archive_drive(db) -> None:
    """The metrics states of one drive: 19 km and 7.6 kWh in 30 minutes."""
    await _archive_window(db)
    await _archive_metrics_drive(db, KEY_ON, 1000.0, 19.0)


async def _archive_metrics_drive(db, key_on: datetime, odometer: float, km: float) -> None:
    for at, ignition, reading, kwh in (
        (key_on - timedelta(minutes=30), "OFF", odometer, 80.0),
        (key_on, "ON", odometer, 80.0),
        (key_on + timedelta(minutes=15), "ON", odometer + km / 2, 76.0),
        (key_on + timedelta(minutes=30), "OFF", odometer + km, 72.4),
    ):
        state = metrics_state(at, ignition, reading, xevBatteryEnergyRemaining=kwh)
        await _archive(db, "metrics", state, at)


async def _archive_two_drives(db) -> None:
    """The 19 km drive and a 30 km one the next day."""
    await _archive_drive(db)
    await _archive_metrics_drive(db, KEY_ON + timedelta(days=1), 1019.0, 30.0)


async def _archive_trip_record(db) -> None:
    """Ford's record of the drive, archived a minute after key-off."""
    record = events_state(KEY_OFF, distance=19.4, energy_wh=7500, duration=1795)
    await _archive(db, "events", record, KEY_OFF + timedelta(minutes=1))


async def _trips(db_session) -> list[EVTripMetrics]:
    result = await db_session.execute(
        select(EVTripMetrics)
        .where(EVTripMetrics.device_id == VIN)
        .order_by(EVTripMetrics.id)
    )
    return list(result.scalars().all())


# ---------------------------------------------------------------------------
# Window + state fetch
# ---------------------------------------------------------------------------


@pytest.mark.db
async def test_the_window_opens_at_the_earliest_archived_state_a_trip_can_come_from(op, db_session):
    await _archive(db_session, "events", events_state(KEY_OFF), KEY_OFF)
    await _archive(
        db_session, "events", events_state(KEY_OFF), KEY_OFF + timedelta(days=3)
    )
    # Trips are folded from metrics, so an older metrics state opens the window.
    await _archive(
        db_session, "metrics", metrics_state(WINDOW, "OFF", 1000.0), WINDOW
    )
    # An entity that is not read does not.
    await _archive(
        db_session, "odometer", {"state": "1000", "attributes": {}}, WINDOW - timedelta(days=9)
    )

    window = await op.recorder_window()

    assert window is not None
    assert window.tzinfo is not None
    assert window.replace(tzinfo=None) == WINDOW.replace(tzinfo=None)


@pytest.mark.db
async def test_empty_archive_gives_no_window_and_no_states(op, db_session):
    assert await op.recorder_window() is None
    assert await op._fetch_states() == []
    assert await op.census(db_session) == 0


@pytest.mark.db
async def test_fetch_states_returns_trip_slugs_ascending(op, db_session):
    """Only trip entities come back, oldest first, each with its own unit system."""
    await _archive(db_session, "events", events_state(WINDOW), WINDOW)
    # Captured after Home Assistant was switched to imperial.
    await _archive(
        db_session,
        "metrics",
        metrics_state(KEY_OFF, "OFF", 1019.0),
        KEY_OFF,
        IMPERIAL_UNIT_SYSTEM,
    )
    await _archive(db_session, "metrics", metrics_state(KEY_ON, "ON", 1000.0), KEY_ON)
    # Archived but not trip entities.
    for slug in ("soc", "elveh", "energytransferlogentry"):
        await _archive(db_session, slug, {"state": "1", "attributes": {}}, KEY_ON)
    db_session.add(
        HARawEvent(
            entity_id=f"device_tracker.fordpass_{VIN}_tracker",
            device_id=VIN,
            slug="tracker",
            state="not_home",
            payload={"state": "not_home", "attributes": {"gps_accuracy": 12}},
            recorded_at=KEY_ON,
            source_system="ha_fordpass",
        )
    )
    await db_session.flush()

    states = await op._fetch_states()

    assert [eid.rsplit("_", 1)[-1] for _, eid, _, _ in states] == [
        "events",
        "metrics",
        "metrics",
    ]
    assert [ts for ts, _, _, _ in states] == [WINDOW, KEY_ON, KEY_OFF]
    assert [config["unit_system"] for _, _, _, config in states] == [
        METRIC_UNIT_SYSTEM,
        METRIC_UNIT_SYSTEM,
        IMPERIAL_UNIT_SYSTEM,
    ]


# ---------------------------------------------------------------------------
# Trips from the archive
# ---------------------------------------------------------------------------


@pytest.mark.db
async def test_replay_rederives_a_drive_from_archived_metrics(op, db_session):
    await _archive_drive(db_session)

    changed = await op.execute(db_session)

    assert changed == 1
    assert op.last_details["errors"] == 0
    assert op.last_details["trips_recovered"] == 1
    [trip] = await _trips(db_session)
    assert trip.source_system == "ha_fordpass"
    assert (utc(trip.start_time), utc(trip.end_time)) == (KEY_ON, KEY_OFF)
    assert float(trip.distance) == pytest.approx(19.0)
    assert float(trip.duration) == pytest.approx(1800.0)
    assert (float(trip.odometer_start), float(trip.odometer_end)) == (1000.0, 1019.0)
    assert float(trip.energy_consumed) == pytest.approx(7.6)


@pytest.mark.db
async def test_replay_writes_no_status_rows(op, db_session):
    """Trips only: the metrics states it replays would otherwise write status rows."""
    await _archive_drive(db_session)

    await op.execute(db_session)

    for model in (EVBatteryStatus, EVVehicleStatus):
        count = await db_session.scalar(
            select(func.count()).select_from(model).where(model.device_id == VIN)
        )
        assert count == 0


@pytest.mark.db
async def test_replay_is_idempotent(op, db_session):
    """A second run over the same archive changes nothing."""
    await _archive_drive(db_session)
    await _archive_trip_record(db_session)

    assert await op.execute(db_session) == 1
    [trip] = await _trips(db_session)
    # Ford's record joined the re-derived drive, and its values won.
    assert float(trip.distance) == pytest.approx(19.4)
    assert float(trip.energy_consumed) == pytest.approx(7.5)
    first = serialize_row(trip)

    second = await op.execute(db_session)

    assert second == 0
    assert op.last_details["trips_recovered"] == 0
    assert [serialize_row(t) for t in await _trips(db_session)] == [first]


@pytest.mark.db
async def test_an_archived_trip_record_fills_the_stored_drive(op, db_session):
    """Ford's record adds what ingestion left empty on the trip already stored."""
    await VehicleFactory.create(db_session, device_id=VIN)
    trip = await TripFactory.create(
        db_session,
        device_id=VIN,
        source_system="ha_fordpass",
        distance=19.4,
        energy_consumed=7.5,
        end_time=KEY_OFF,
        duration=None,
        efficiency=None,
    )
    await _archive_window(db_session)
    await _archive_trip_record(db_session)

    assert await op.census(db_session) == 1
    changed = await op.execute(db_session)

    assert changed == 1
    assert op.last_details["errors"] == 0
    assert op.last_details["trips_recovered"] == 0
    assert op.last_details["filled"]["duration"] == 1
    assert op.last_details["filled"]["cabin_temp"] == 1
    assert float(trip.duration) == pytest.approx(1795.0)
    assert trip.start_time == KEY_OFF - timedelta(seconds=1795)
    assert float(trip.ambient_temp) == pytest.approx(23.0)
    assert float(trip.cabin_temp) == pytest.approx(21.0)
    assert float(trip.outside_air_temp) == pytest.approx(24.0)
    assert [t.id for t in await _trips(db_session)] == [trip.id]


@pytest.mark.db
async def test_a_trip_record_alone_recovers_no_trip(op, db_session):
    """Ford's record never makes a trip; with no stored drive it is dropped."""
    await _archive_window(db_session)
    await _archive_trip_record(db_session)

    assert await op.execute(db_session) == 0
    assert await _trips(db_session) == []


@pytest.mark.db
async def test_apply_never_consults_the_live_supervisor(op, db_session, monkeypatch):
    """Archived rows carry their own unit system; today's live config is never read."""
    from web.services.ingestion.supervisor import supervisor

    consulted: list[tuple[tuple, dict]] = []
    real_get_runtime = supervisor.get_runtime

    def _recording(*args, **kwargs):
        consulted.append((args, kwargs))
        return real_get_runtime(*args, **kwargs)

    monkeypatch.setattr(supervisor, "get_runtime", _recording)
    await _archive_drive(db_session)

    await op.apply(db_session)

    assert not consulted, f"ArchiveReplay.apply() consulted the live supervisor: {consulted}"


@pytest.mark.db
async def test_replay_does_not_recover_a_drive_already_stored(op, db_session):
    """The twin a consolidation removed must not come back as a recovered trip."""
    await _archive_drive(db_session)
    await op.execute(db_session)
    [recovered] = await _trips(db_session)
    drive = serialize_row(recovered)

    # What consolidation leaves: the drive under another trip_id, with readings
    # slightly apart from the ones replay derives.
    await db_session.delete(recovered)
    await db_session.flush()
    await TripFactory.create(
        db_session,
        device_id=VIN,
        source_system="ha_fordpass",
        end_time=recovered.end_time,
        start_time=recovered.start_time,
        distance=float(drive["distance"]) * 1.02,
        energy_consumed=float(drive["energy_consumed"]) * 1.02,
        duration=drive["duration"],
    )

    await op.execute(db_session)

    assert len(await _trips(db_session)) == 1
    assert op.last_details["trips_recovered"] == 0


@pytest.mark.db
async def test_a_failing_state_does_not_poison_the_states_after_it(db_session):
    """A bad statement aborts the transaction; each event's savepoint contains it."""

    async def _dispatch(event: ArchivedEvent, ctx: IngestContext, session) -> None:
        if event.entity_id.endswith("_events"):
            await session.execute(text("INSERT INTO no_such_table VALUES (1)"))
        else:
            await set_app_setting(session, f"replayed:{event.entity_id}", "yes")

    ha_config = {"unit_system": METRIC_UNIT_SYSTEM}
    slugs = ("metrics", "events", "energytransferlogentry")
    events = [ArchivedEvent(KEY_OFF, entity_id(slug, VIN), {}, ha_config) for slug in slugs]

    stats = await replay_events(events, db_session, dispatch=_dispatch)

    assert (stats.replayed, stats.errors) == (2, 1)
    assert [(f.slug, f.count) for f in stats.failures] == [("events", 1)]
    keys = [f"replayed:{entity_id(slug, VIN)}" for slug in slugs]
    assert list((await get_app_settings_dict(db_session, keys)).values()) == ["yes", "", "yes"]


@pytest.mark.db
async def test_csv_import_trip_is_left_byte_identical(op, db_session):
    """An imported trip for the archived drive is neither changed nor doubled."""
    await VehicleFactory.create(db_session, device_id=VIN)
    trip = await TripFactory.create(
        db_session,
        device_id=VIN,
        source_system="csv_import",
        distance=19.0,
        energy_consumed=7.6,
        end_time=KEY_OFF,
        duration=None,
    )
    before = serialize_row(trip)
    await _archive_drive(db_session)
    await _archive_trip_record(db_session)

    assert await op.census(db_session) == 0  # invisible to the census
    changed = await op.execute(db_session)

    assert changed == 0
    assert op.last_details["errors"] == 0
    assert [serialize_row(t) for t in await _trips(db_session)] == [before]


@pytest.mark.db
async def test_apply_never_writes_back_to_the_archive(op, db_session):
    """Archiving happens in the transport, above the adapter replay drives."""
    await _archive_drive(db_session)
    await _archive_trip_record(db_session)
    before = await db_session.scalar(select(func.count()).select_from(HARawEvent))

    await op.apply(db_session)

    after = await db_session.scalar(select(func.count()).select_from(HARawEvent))
    assert after == before


@pytest.mark.db
async def test_preview_persists_nothing():
    """The dry-run replays inside a rollback session and leaves no trips.

    Runs on its own engine with committed archive rows: rollback_session
    opens a second connection, which deadlocks against the row locks the
    db_session fixture's open transaction holds. The committed rows are
    deleted in the finally block, which assumes a serial test suite — no
    other test may be reading ha_raw_events concurrently.
    """
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from db.models.vehicle import EVVehicle
    from tests.conftest import TEST_DB_URL, _attach_sqlite_pragmas

    engine = create_async_engine(TEST_DB_URL)
    _attach_sqlite_pragmas(engine)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with sessions() as db:
            await _archive_drive(db)
            await db.commit()

        op = ArchiveReplay(session_factory=sessions)
        op._rollback_engine = engine
        preview = await op.preview(None)

        [diff] = preview.diffs
        assert diff.action == "insert"
        assert diff.after["device_id"] == VIN
        # A recovered row names the archived state it was rebuilt from.
        [group] = preview.groups
        assert group.context["replayed from"] == "LightningROD event archive"
        assert entity_id("metrics", VIN) in group.context["states applied"]
        async with sessions() as db:
            persisted = await db.scalar(
                select(func.count())
                .select_from(EVTripMetrics)
                .where(EVTripMetrics.device_id == VIN)
            )
        assert persisted == 0
    finally:
        async with sessions() as db:
            for model in (HARawEvent, EVTripMetrics, EVVehicle):
                await db.execute(delete(model).where(model.device_id == VIN))
            await db.commit()
        await engine.dispose()


# ---------------------------------------------------------------------------
# Selection and skips
# ---------------------------------------------------------------------------


async def _distances(db) -> list[float]:
    return sorted(float(t.distance) for t in await _trips(db))


@pytest.mark.db
async def test_recovered_trip_keys_match_between_preview_and_apply():
    """A key ticked in the dry-run preview selects the same trip at apply."""
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from db.models.vehicle import EVVehicle
    from tests.conftest import TEST_DB_URL, _attach_sqlite_pragmas

    engine = create_async_engine(TEST_DB_URL)
    _attach_sqlite_pragmas(engine)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with sessions() as db:
            await _archive_two_drives(db)
            await db.commit()

        op = ArchiveReplay(session_factory=sessions)
        op._rollback_engine = engine
        preview = await op.preview(None)
        keys = {g.key: float(g.diffs[0].after["distance"]) for g in preview.groups}
        assert sorted(keys.values()) == [19.0, 30.0]
        assert all(key.startswith("new:") for key in keys)
        chosen = next(key for key, distance in keys.items() if distance == 30.0)

        async with sessions() as db:
            result = await op.apply(db, keys=[chosen])
            assert result.details["trips_recovered"] == 1
            assert await _distances(db) == [30.0]
            await db.rollback()
    finally:
        async with sessions() as db:
            for model in (HARawEvent, EVTripMetrics, EVVehicle):
                await db.execute(delete(model).where(model.device_id == VIN))
            await db.commit()
        await engine.dispose()


@pytest.mark.db
async def test_skipped_recovery_is_not_inserted(op, db_session):
    await _archive_two_drives(db_session)
    # Learn both recoveries' keys, then undo them so apply starts clean.
    _details, groups = await op._replay(db_session)
    skipped, kept = groups
    for group in groups:
        await db_session.delete(await db_session.get(EVTripMetrics, group.diffs[0].row_id))
    await db_session.flush()
    await add_skips(db_session, op.slug, [skipped.key])

    result = await op.apply(db_session)

    assert result.details["trips_recovered"] == 1
    assert await _distances(db_session) == [float(kept.diffs[0].after["distance"])]


# ---------------------------------------------------------------------------
# Registry wiring
# ---------------------------------------------------------------------------


def test_tracker_is_not_a_trip_entity():
    assert "tracker" not in ArchiveReplay.TRIP_ENTITY_SUFFIXES


def test_registered_between_telemetry_derive_and_recorder_replay():
    from web.services.repair.registry import REPAIR_REGISTRY

    slugs = [op.slug for op in REPAIR_REGISTRY]
    assert slugs.index("archive-replay") == slugs.index("telemetry-derive") + 1
    assert slugs.index("archive-replay") == slugs.index("recorder-replay") - 1
