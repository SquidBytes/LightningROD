"""Unit bugs a user reported, each driven through the adapter as their install sent it.

The reporter ran metric Home Assistant with the vehicle set to display miles:
`metric_ha_imperial_vehicle.json`.
"""

from __future__ import annotations

import copy
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import select

from db.models.battery_status import EVBatteryStatus
from db.models.charging_session import EVChargingSession
from db.models.trip_metrics import EVTripMetrics
from tests.test_ha_fordpass.states import IMPERIAL, METRIC, deliver, metrics_state
from web.services.sources.ford.ha_fordpass.adapter import ingest_event
from web.unit_system import convert_distance
from web.util.timestamps import utc

pytestmark = [pytest.mark.ha_sim, pytest.mark.db]

FIXTURES_DIR = Path(__file__).parent.parent / "fixtures" / "ha_payloads"
DEVICE = "YOUR_VIN"
# Ford's trip record in the fixtures ends here after 1800 s; the metrics are read at 12:00.
RECORD_END = datetime(2026, 4, 19, 11, 45, tzinfo=UTC)
JUST_BEFORE_THE_READING = datetime(2026, 4, 19, 11, 59, tzinfo=UTC)


def _load(name: str = "metric_ha_imperial_vehicle.json") -> dict:
    """The fixture's states by slug."""
    payload = json.loads((FIXTURES_DIR / name).read_text())
    return {entity_id.rsplit("_", 1)[1]: state for entity_id, state in payload.items()}


async def _drive(db, end: datetime, *, km: float = 18.5) -> None:
    """A 30 minute drive ending at `end`, as the metrics entity reports it."""
    start = end.replace(minute=end.minute - 30)
    for at, ignition, odometer, energy in (
        (start.replace(minute=start.minute - 5), "OFF", 42000.0 - km, 80.0),
        (start, "ON", 42000.0 - km, 80.0),
        (end, "OFF", 42000.0, 73.0),
    ):
        state = metrics_state(at, ignition, odometer, xevBatteryEnergyRemaining=energy)
        await deliver(db, "metrics", state, METRIC, DEVICE)


async def _all(db, model) -> list:
    return list((await db.execute(select(model).where(model.device_id == DEVICE))).scalars())


async def _battery_at_the_reading(db) -> EVBatteryStatus:
    rows = await _all(db, EVBatteryStatus)
    return max(rows, key=lambda row: row.recorded_at)


async def test_a_19_km_trip_is_stored_as_19_km_not_30(db_session):
    """Stored 30.6 km once: a value already in km was multiplied by 1.609."""
    await _drive(db_session, RECORD_END)

    await deliver(db_session, "events", _load()["events"], METRIC, DEVICE)

    (trip,) = await _all(db_session, EVTripMetrics)
    assert trip.distance == 19
    assert convert_distance(trip.distance, "us") == pytest.approx(11.8, abs=0.05)


@pytest.mark.parametrize(
    ("fixture_name", "ctx", "sent"),
    [
        ("metric_ha_imperial_vehicle.json", METRIC, 103),
        ("imperial_ha_imperial_vehicle.json", IMPERIAL, 64),
    ],
)
async def test_64_miles_added_is_103_km_however_home_assistant_sends_it(
    db_session, fixture_name, ctx, sent
):
    """Stored 165.8 km once, and showed 102 mi where the vehicle said 64."""
    log = _load(fixture_name)["energytransferlogentry"]
    assert log["attributes"]["plugDetails"]["totalDistanceAdded"] == sent

    await deliver(db_session, "energytransferlogentry", log, ctx, DEVICE)

    (session,) = await _all(db_session, EVChargingSession)
    assert session.distance_added == pytest.approx(103, abs=0.01)
    assert convert_distance(session.distance_added, "us") == pytest.approx(64, abs=0.01)


async def test_one_drive_reported_by_metrics_and_by_fords_record_is_one_trip(db_session):
    """Every trip appeared twice once, at 122 km and at 196 km."""
    events = _load()["events"]
    await _drive(db_session, RECORD_END)

    await deliver(db_session, "events", events, METRIC, DEVICE)
    # Both again, as a reconnect re-sends them.
    switch_off = metrics_state(RECORD_END, "OFF", 42000.0, xevBatteryEnergyRemaining=73.0)
    await ingest_event(f"sensor.fordpass_{DEVICE}_metrics", switch_off, METRIC, db_session)
    await ingest_event(f"sensor.fordpass_{DEVICE}_events", events, METRIC, db_session)

    (trip,) = await _all(db_session, EVTripMetrics)
    assert (trip.distance, trip.duration) == (19, 1800)
    assert (utc(trip.start_time), utc(trip.end_time)) == (RECORD_END.replace(minute=15), RECORD_END)


@pytest.mark.parametrize(("sent", "kwh"), [(131000, 131.0), (141.2, 141.2)])
async def test_battery_capacity_is_stored_as_kwh_whether_sent_as_wh_or_kwh(db_session, sent, kwh):
    """Wh read as kWh made battery health 91,000%; kWh divided by 1000 made it 0.1 kWh."""
    metrics = _load()["metrics"]
    metrics["attributes"]["xevBatteryCapacity"]["value"] = sent

    await deliver(db_session, "metrics", metrics, METRIC, DEVICE)

    (battery,) = await _all(db_session, EVBatteryStatus)
    assert battery.hv_battery_capacity == pytest.approx(kwh)


async def test_regen_and_score_reach_the_trip_from_the_metrics_entity(db_session):
    """The Range Regenerated card stayed empty for installs with no elveh entity."""
    await _drive(db_session, JUST_BEFORE_THE_READING)
    (trip,) = await _all(db_session, EVTripMetrics)
    assert (trip.range_regenerated, trip.charge_regenerated) != (2.1, 85)

    await deliver(db_session, "metrics", _load()["metrics"], METRIC, DEVICE)

    assert (trip.range_regenerated, trip.charge_regenerated) == (2.1, 85)


async def test_a_later_metrics_reading_refreshes_regen_on_the_same_trip(db_session):
    metrics = _load()["metrics"]
    await _drive(db_session, JUST_BEFORE_THE_READING)
    await deliver(db_session, "metrics", metrics, METRIC, DEVICE)

    later = copy.deepcopy(metrics)
    later["last_updated"] = "2026-04-19T12:00:30+00:00"
    later["attributes"]["tripXevBatteryRangeRegenerated"] = {
        "updateTime": "2026-04-19T12:00:30Z", "value": 2.6,
    }
    await deliver(db_session, "metrics", later, METRIC, DEVICE)

    (trip,) = await _all(db_session, EVTripMetrics)
    assert trip.range_regenerated == 2.6


async def test_a_260_mile_max_range_is_stored_as_418_km(db_session):
    """Stored 673 km once, so battery health read 418 mi where the vehicle said 260."""
    for slug, state in _load().items():
        await deliver(db_session, slug, state, METRIC, DEVICE)

    battery = await _battery_at_the_reading(db_session)
    assert battery.hv_battery_max_range == 418
    assert convert_distance(battery.hv_battery_max_range, "us") == pytest.approx(260, abs=0.5)

