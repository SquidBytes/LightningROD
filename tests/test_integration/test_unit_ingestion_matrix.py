"""The unit matrix: four Home Assistant / vehicle-display combinations, one stored result.

Each fixture is ingested under the unit system its Home Assistant reports, and
every stored value must come out metric and identical.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import select

from db.models.battery_status import EVBatteryStatus
from db.models.charging_session import EVChargingSession
from db.models.location import EVLocation
from db.models.trip_metrics import EVTripMetrics
from db.models.vehicle import EVVehicle
from db.models.vehicle_status import EVVehicleStatus
from tests.test_ha_fordpass.states import IMPERIAL, METRIC, deliver, metrics_state
from web.services.pipeline.context import IngestContext
from web.services.sources.ford.ha_fordpass.adapter import ingest_event
from web.services.sources.ford.ha_fordpass.entities import parse_entity_id
from web.services.sources.ford.ha_fordpass.parser import PARSERS, parse_events_entity

pytestmark = [pytest.mark.ha_sim, pytest.mark.db]

FIXTURES_DIR = Path(__file__).parent.parent / "fixtures" / "ha_payloads"
DEVICE = "YOUR_VIN"
EVENTS = f"sensor.fordpass_{DEVICE}_events"
TABLES = (EVBatteryStatus, EVVehicleStatus, EVTripMetrics, EVChargingSession, EVLocation, EVVehicle)

# Fixture -> (the context its Home Assistant gives, the distance added as the fixture sends it).
MATRIX = {
    "metric_ha_metric_vehicle.json": (METRIC, 103),
    "metric_ha_imperial_vehicle.json": (METRIC, 103),
    "imperial_ha_metric_vehicle.json": (IMPERIAL, 64),
    "imperial_ha_imperial_vehicle.json": (IMPERIAL, 64),
}
CASES = [pytest.param(name, ctx, sent, id=name) for name, (ctx, sent) in MATRIX.items()]

# The fixtures' trip record ends at 11:45 after 1800 s; their metrics are read at 12:00.
READ_AT = datetime(2026, 4, 19, 12, 0, tzinfo=UTC)


def _load(name: str) -> dict:
    return json.loads((FIXTURES_DIR / name).read_text())


def _at(hour: int, minute: int) -> datetime:
    return datetime(2026, 4, 19, hour, minute, tzinfo=UTC)


async def _store_the_drive(db, ctx: IngestContext) -> None:
    """The drive Ford's record describes, as the odometer saw it: 18.5 km, 7.0 kWh."""
    for at, ignition, odometer, energy in (
        (_at(11, 10), "OFF", 41981.5, 80.0),
        (_at(11, 15), "ON", 41981.5, 80.0),
        (_at(11, 30), "ON", 41990.0, 76.0),
        (_at(11, 45), "OFF", 42000.0, 73.0),
    ):
        state = metrics_state(at, ignition, odometer, xevBatteryEnergyRemaining=energy)
        await deliver(db, "metrics", state, ctx, DEVICE)


async def _feed(db, payload: dict, ctx: IngestContext, *, read: bool) -> list:
    """Deliver the fixture's entities that are read, or the ones that are not."""
    results = []
    for entity_id, state in payload.items():
        entity = parse_entity_id(entity_id)
        assert entity is not None and entity.device_id == DEVICE
        if (entity.slug in PARSERS) == read:
            results.append(await deliver(db, entity.slug, state, ctx, DEVICE))
    return results


async def _stored(db) -> dict[str, list]:
    await db.flush()
    return {
        model.__tablename__: list((await db.execute(select(model.__table__).order_by(model.id))).all())
        for model in TABLES
    }


async def _one(db, model, *where):
    return (await db.execute(select(model).where(model.device_id == DEVICE, *where))).scalar_one()


@pytest.mark.parametrize(("fixture_name", "ctx", "sent"), CASES)
async def test_every_fixture_stores_the_same_metric_values(db_session, fixture_name, ctx, sent):
    payload = _load(fixture_name)
    log = payload[f"sensor.fordpass_{DEVICE}_energytransferlogentry"]
    assert log["attributes"]["plugDetails"]["totalDistanceAdded"] == sent

    await _store_the_drive(db_session, ctx)
    await _feed(db_session, payload, ctx, read=True)

    battery = await _one(db_session, EVBatteryStatus, EVBatteryStatus.recorded_at == READ_AT)
    assert (battery.hv_battery_range, battery.hv_battery_max_range) == (260, 418)
    assert battery.ingest_schema_version == 2

    session = await _one(db_session, EVChargingSession)
    assert session.distance_added == pytest.approx(103, abs=0.01)
    assert session.ingest_schema_version == 2

    trip = await _one(db_session, EVTripMetrics)
    assert (trip.distance, trip.energy_consumed, trip.duration) == (19, 7.6, 1800)


@pytest.mark.parametrize(("fixture_name", "ctx", "sent"), CASES)
def test_the_trip_record_is_19_km_whatever_home_assistant_is_set_to(fixture_name, ctx, sent):
    (trip,) = parse_events_entity(_load(fixture_name)[EVENTS], DEVICE, ctx)

    assert trip.values["distance"] == 19


@pytest.mark.parametrize(("fixture_name", "ctx", "sent"), CASES)
async def test_the_trip_record_without_a_stored_drive_makes_no_trip(
    db_session, fixture_name, ctx, sent
):
    await ingest_event(EVENTS, _load(fixture_name)[EVENTS], ctx, db_session)

    assert (await _stored(db_session))["ev_trip_metrics"] == []


@pytest.mark.parametrize(("fixture_name", "ctx", "sent"), CASES)
async def test_entities_that_are_not_read_change_nothing(db_session, fixture_name, ctx, sent):
    payload = _load(fixture_name)
    await _store_the_drive(db_session, ctx)
    await _feed(db_session, payload, ctx, read=True)
    before = await _stored(db_session)

    results = await _feed(db_session, payload, ctx, read=False)

    # soc, elveh, elvehcharging, outsidetemp and cabintemperature.
    assert results == [[]] * 5
    assert await _stored(db_session) == before
