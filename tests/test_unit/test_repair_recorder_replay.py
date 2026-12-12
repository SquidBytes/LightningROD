"""RecorderReplay: window probe, merge order, trip records, revert, dry-run, disconnected.

Recorder history is not in `ha_raw_events`, so this operation cannot fold a
drive from `metrics`; it applies Ford's trip records to trips already stored.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, func, select

from db.models.battery_status import EVBatteryStatus
from db.models.trip_metrics import EVTripMetrics
from db.models.vehicle import EVVehicle
from db.models.vehicle_status import EVVehicleStatus
from tests.factories.trips import TripFactory
from tests.factories.vehicles import VehicleFactory
from tests.test_ha_fordpass.states import entity_id, events_state, metrics_state
from web.services.repair import add_skips
from web.services.repair.recorder_replay import RecorderReplay
from web.services.repair.snapshot import serialize_row

pytestmark = pytest.mark.unit

VIN = "TESTVIN001"
KEY_OFF = datetime(2026, 4, 19, 12, 0, tzinfo=UTC)


def _entity(suffix: str) -> str:
    return entity_id(suffix, VIN)


class FakeRuntime:
    """Minimal HAWebSocketRuntime stand-in serving canned per-entity history."""

    def __init__(self, histories: dict[str, list[dict]], connected: bool = True):
        self._ha_config = {"unit_system": {"length": "km", "temperature": "°C"}}
        self.config_id = 1
        self.detected_vin = VIN
        self.health = {"connected": connected}
        self._histories = histories
        self.calls: list[tuple[str, str | None, str | None]] = []

    async def _fetch_entity_history(
        self, entity_id, start_time_iso=None, end_time_iso=None
    ):
        self.calls.append((entity_id, start_time_iso, end_time_iso))
        start = datetime.fromisoformat(start_time_iso) if start_time_iso else None
        end = datetime.fromisoformat(end_time_iso) if end_time_iso else None
        out = []
        for state in self._histories.get(entity_id, []):
            ts = datetime.fromisoformat(state["last_updated"])
            if (start is None or ts >= start) and (end is None or ts < end):
                out.append(state)
        return out


def _record_histories() -> dict[str, list[dict]]:
    """Ford's record of the drive that ended at KEY_OFF, and the metrics state beside it."""
    return {
        _entity("events"): [events_state(KEY_OFF, distance=19.4, energy_wh=7500, duration=1795)],
        _entity("metrics"): [metrics_state(KEY_OFF, "OFF", 1019.0)],
    }


async def _stored_trip(db, source_system: str = "ha_fordpass") -> EVTripMetrics:
    """The drive as ingestion left it: no duration, no temperatures."""
    return await TripFactory.create(
        db,
        device_id=VIN,
        source_system=source_system,
        distance=19.4,
        energy_consumed=7.5,
        end_time=KEY_OFF,
        duration=None,
        efficiency=None,
    )


async def _trip_count(db) -> int:
    return await db.scalar(
        select(func.count()).select_from(EVTripMetrics).where(EVTripMetrics.device_id == VIN)
    )


# ---------------------------------------------------------------------------
# Window probe + chronological merge
# ---------------------------------------------------------------------------


async def test_recorder_window_is_the_earliest_events_state():
    histories = {
        _entity("events"): [
            events_state(KEY_OFF + timedelta(hours=4)),
            events_state(KEY_OFF),
        ],
        _entity("metrics"): [metrics_state(KEY_OFF - timedelta(days=1), "OFF", 1000.0)],
    }
    runtime = FakeRuntime(histories)
    op = RecorderReplay(runtime=runtime)

    assert await op.recorder_window() == KEY_OFF
    # Cached: a second ask does not probe Home Assistant again.
    assert await op.recorder_window() == KEY_OFF
    assert runtime.calls == [(_entity("events"), None, None)]


async def test_fetch_states_merges_chronologically():
    """States from both trip entities come back ascending by state timestamp."""
    histories = {
        _entity("events"): [
            events_state(KEY_OFF),
            events_state(KEY_OFF + timedelta(hours=4)),
        ],
        _entity("metrics"): [
            metrics_state(KEY_OFF + timedelta(hours=3), "OFF", 1019.0),
            metrics_state(KEY_OFF + timedelta(hours=1), "ON", 1019.0),
        ],
        # Not a trip entity: never fetched.
        _entity("elveh"): [{"state": "260", "attributes": {}, "last_updated": KEY_OFF.isoformat()}],
    }
    runtime = FakeRuntime(histories)
    op = RecorderReplay(runtime=runtime)

    states = await op._fetch_states()

    timestamps = [ts for ts, _, _, _ in states]
    assert timestamps == sorted(timestamps)
    suffixes = [eid.rsplit("_", 1)[-1] for _, eid, _, _ in states]
    assert suffixes == ["events", "metrics", "metrics", "events"]
    # Recorder history is all one live runtime's, so no per-state config.
    assert all(config is None for _, _, _, config in states)
    assert _entity("elveh") not in {call[0] for call in runtime.calls}


# ---------------------------------------------------------------------------
# Trip records + idempotency
# ---------------------------------------------------------------------------


@pytest.mark.db
async def test_execute_fills_null_fields_and_is_idempotent(db_session):
    """A trip record fills the stored drive; a second run changes nothing."""
    await VehicleFactory.create(db_session, device_id=VIN)
    trip = await _stored_trip(db_session)

    async def _status_counts() -> tuple[int, int]:
        battery = await db_session.scalar(select(func.count()).select_from(EVBatteryStatus))
        vehicle = await db_session.scalar(select(func.count()).select_from(EVVehicleStatus))
        return battery, vehicle

    status_before = await _status_counts()

    op = RecorderReplay(runtime=FakeRuntime(_record_histories()))
    assert await op.census(db_session) == 1

    changed = await op.execute(db_session)

    assert changed == 1
    details = op.last_details
    assert details["states_replayed"] == 2
    assert details["errors"] == 0
    assert details["trips_recovered"] == 0
    assert details["filled"]["duration"] == 1
    assert details["filled"]["ambient_temp"] == 1
    assert float(trip.duration) == pytest.approx(1795.0)
    assert float(trip.ambient_temp) == pytest.approx(23.0)
    assert float(trip.cabin_temp) == pytest.approx(21.0)
    assert float(trip.outside_air_temp) == pytest.approx(24.0)
    assert trip.start_time == KEY_OFF - timedelta(seconds=1795)

    # Trips only: the replayed metrics state writes no status row.
    assert await _status_counts() == status_before

    second = await op.execute(db_session)
    assert second == 0
    assert op.last_details["filled"] == {}
    assert op.last_details["trips_recovered"] == 0


# ---------------------------------------------------------------------------
# Protected rows
# ---------------------------------------------------------------------------


@pytest.mark.db
async def test_csv_import_row_stays_byte_identical(db_session):
    await VehicleFactory.create(db_session, device_id=VIN)
    trip = await _stored_trip(db_session, "csv_import")
    before = serialize_row(trip)

    op = RecorderReplay(runtime=FakeRuntime(_record_histories()))
    assert await op.census(db_session) == 0  # invisible to the census

    changed = await op.execute(db_session)

    assert changed == 0
    assert serialize_row(trip) == before
    assert await _trip_count(db_session) == 1


# ---------------------------------------------------------------------------
# Census-0 apply
# ---------------------------------------------------------------------------


@pytest.mark.db
async def test_apply_replays_at_census_zero_and_makes_no_trip_from_a_record(db_session):
    """apply() replays with nothing to snapshot; a record with no stored drive is dropped."""
    op = RecorderReplay(runtime=FakeRuntime(_record_histories()))
    assert await op.census(db_session) == 0

    result = await op.apply(db_session)

    assert result.run_id is None
    assert result.snapshot_rows == 0
    assert result.details["states_replayed"] == 2
    assert result.details["errors"] == 0
    assert result.affected == 0
    assert await _trip_count(db_session) == 0


# ---------------------------------------------------------------------------
# Dry-run preview
# ---------------------------------------------------------------------------


@pytest.mark.db
async def test_preview_returns_diffs_but_persists_nothing():
    """Preview replays against a committed trip, on its own engine, and leaves it unchanged."""
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from tests.conftest import TEST_DB_URL, _attach_sqlite_pragmas

    engine = create_async_engine(TEST_DB_URL)
    _attach_sqlite_pragmas(engine)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    op = RecorderReplay(runtime=FakeRuntime(_record_histories()))
    op._rollback_engine = engine
    try:
        async with sessions() as db:
            trip_id = (await _stored_trip(db)).id
            await db.commit()

        preview = await op.preview(None)

        [diff] = preview.diffs
        assert (diff.action, diff.row_id) == ("update", trip_id)
        assert diff.before["duration"] is None
        assert float(diff.after["duration"]) == pytest.approx(1795.0)
        # The row names the state that changed it, to check against Home Assistant.
        [group] = preview.groups
        assert group.key == op.update_key(trip_id)
        assert group.context["replayed from"] == op.source_label
        assert _entity("events") in group.context["states applied"]

        async with sessions() as db:
            persisted = await db.get(EVTripMetrics, trip_id)
            assert persisted.duration is None
            assert persisted.cabin_temp is None
    finally:
        async with sessions() as db:
            for model in (EVTripMetrics, EVVehicle):
                await db.execute(delete(model).where(model.device_id == VIN))
            await db.commit()
        await engine.dispose()


# ---------------------------------------------------------------------------
# Disconnected / missing runtime
# ---------------------------------------------------------------------------


async def test_disconnected_runtime_census_zero():
    op = RecorderReplay(runtime=FakeRuntime(_record_histories(), connected=False))
    assert await op.recorder_window() is None
    assert await op.census(None) == 0
    assert await op._fetch_states() == []


async def test_missing_runtime_census_zero(monkeypatch):
    from web.services.ingestion.supervisor import supervisor

    monkeypatch.setattr(supervisor, "_runtimes", {})
    op = RecorderReplay()  # falls back to the supervisor lookup -> None
    assert await op.recorder_window() is None
    assert await op.census(None) == 0
    assert await op.affected_rows(None) == []


# ---------------------------------------------------------------------------
# Runtime end_time forwarding
# ---------------------------------------------------------------------------


async def test_fetch_entity_history_forwards_end_time(monkeypatch):
    """end_time_iso becomes the end_time query param; omitted when None."""
    import httpx

    from web.services.ingestion.ha_websocket import HAWebSocketRuntime

    captured: dict = {}

    class _FakeResponse:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return [[{"state": "ok"}]]

    async def _fake_get(self, url, params=None, headers=None):
        captured["url"] = url
        captured["params"] = params
        return _FakeResponse()

    monkeypatch.setattr(httpx.AsyncClient, "get", _fake_get)
    runtime = HAWebSocketRuntime(1, "http://ha.test:8123", "token")

    states = await runtime._fetch_entity_history(
        "sensor.test",
        "2026-04-01T00:00:00+00:00",
        end_time_iso="2026-04-02T00:00:00+00:00",
    )
    assert states == [{"state": "ok"}]
    assert captured["url"].endswith("/api/history/period/2026-04-01T00:00:00+00:00")
    assert captured["params"]["end_time"] == "2026-04-02T00:00:00+00:00"

    await runtime._fetch_entity_history("sensor.test")
    assert "end_time" not in captured["params"]


# ---------------------------------------------------------------------------
# Selection and skips
# ---------------------------------------------------------------------------


@pytest.mark.db
async def test_skipped_update_is_reverted_and_leaves_the_census(db_session):
    await VehicleFactory.create(db_session, device_id=VIN)
    trip = await _stored_trip(db_session)
    before = serialize_row(trip)
    op = RecorderReplay(runtime=FakeRuntime(_record_histories()))
    assert await op.census(db_session) == 1

    await add_skips(db_session, op.slug, [op.update_key(trip.id)])

    assert await op.census(db_session) == 0
    assert await op.execute(db_session) == 0
    assert serialize_row(trip) == before
