"""One row per drive when Home Assistant and FordConnect both record it."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from db.models.trip_metrics import EVTripMetrics
from tests.factories.trips import TripFactory
from tests.test_fcon.payloads import telemetry
from tests.test_ha_fordpass.states import (
    METRIC,
    deliver,
    entity_id,
    events_state,
    metrics_state,
)
from web.services.pipeline.context import IngestContext
from web.services.pipeline.trips import PRECEDENCE, compute_trip_id, merge_changes
from web.services.source_system import SourceSystem
from web.services.sources.ford.fcon import adapter as fcon_adapter
from web.services.sources.ford.fcon.raw_store import FconRawArchive
from web.services.sources.ford.ha_fordpass import adapter as ha_adapter

VIN = "YOURVIN0000000001"
DEVICE = VIN.lower()
T0 = datetime(2026, 9, 1, 8, 0, tzinfo=UTC)
FCON = IngestContext("fcon", 1)
# Ford stamps its trip record half a minute after the ignition went off.
KEY_OFF = T0 + timedelta(minutes=25, seconds=30)
KEYOFF = KEY_OFF.strftime("%Y-%m-%dT%H:%M:%SZ")

# (minutes, ignition, odometer, other metrics): what Ford reported during the drive.
DRIVE = (
    (-5, "OFF", 1000.0, {}),
    (0, "ON", 1000.0, {"xevBatteryEnergyRemaining": 80.0}),
    (10, "ON", 1006.0, {"brakeTorque": 500.0}),
    (20, "ON", 1012.0, {}),
    (25, "OFF", 1013.0, {"xevBatteryEnergyRemaining": 77.4, "outsideTemperature": 24.0}),
)
# Regen as Home Assistant's metrics entity carried it at switch-off.
HA_REGEN = {"tripXevBatteryChargeRegenerated": 2.0, "tripXevBatteryRangeRegenerated": 3.0}


def _iso(minutes: float) -> str:
    return (T0 + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _fcon(minutes: float, ignition: str, odometer: float, **values) -> dict:
    p = telemetry(_iso(minutes), ignitionStatus=ignition, odometer=odometer, **values)
    p["vin"] = VIN
    return p


FCON_DRIVE = [_fcon(minutes, ignition, odometer, **values) for minutes, ignition, odometer, values in DRIVE]


async def _feed_fcon(db) -> None:
    archive = FconRawArchive()
    for p in FCON_DRIVE:
        if await archive.store(db, 1, "telemetry", p, T0):
            await fcon_adapter.process_sample("telemetry", p, db, FCON)
    await db.flush()


def _ha_states(distance: float = 12.6) -> list[tuple[str, dict]]:
    """The drive as Home Assistant's metrics entity reported it, then Ford's trip record."""
    states = []
    for minutes, ignition, odometer, values in DRIVE:
        regen = HA_REGEN if minutes == 25 else {}
        at = T0 + timedelta(minutes=minutes)
        states.append(("metrics", metrics_state(at, ignition, odometer, **values, **regen)))
    record = events_state(
        KEY_OFF, sent=KEY_OFF + timedelta(seconds=10), distance=distance, energy_wh=2400.0, duration=1510.0
    )
    return [*states, ("events", record)]


async def _feed_ha(db, *, record_first: bool = False, distance: float = 12.6) -> None:
    states = _ha_states(distance)
    for slug, state in [states[-1], *states[:-1]] if record_first else states:
        await deliver(db, slug, state, device_id=DEVICE)
    await db.flush()


async def _refeed_ha(db) -> None:
    """The same states again, as a replay hands them over: nothing new is archived."""
    for slug, state in _ha_states():
        await ha_adapter.ingest_event(entity_id(slug, DEVICE), state, METRIC, db)
    await db.flush()


async def _trips(db) -> list[EVTripMetrics]:
    rows = (await db.execute(
        select(EVTripMetrics).where(EVTripMetrics.device_id == DEVICE)
    )).scalars().all()
    for r in rows:
        await db.refresh(r)
    return list(rows)


def _f(v) -> float | None:
    return None if v is None else float(v)


def _snapshot(row: EVTripMetrics) -> dict:
    def ts(v):
        return v if v is None or v.tzinfo else v.replace(tzinfo=UTC)

    return {
        "start_time": ts(row.start_time), "end_time": ts(row.end_time),
        "duration": _f(row.duration), "distance": _f(row.distance),
        "energy_consumed": _f(row.energy_consumed), "efficiency": _f(row.efficiency),
        "odometer_start": _f(row.odometer_start), "odometer_end": _f(row.odometer_end),
        "ambient_temp": _f(row.ambient_temp), "cabin_temp": _f(row.cabin_temp),
        "outside_air_temp": _f(row.outside_air_temp),
        "charge_regenerated": _f(row.charge_regenerated), "range_regenerated": _f(row.range_regenerated),
        "brake_torque": _f(row.brake_torque), "source_system": row.source_system,
        "trip_id": row.trip_id,
    }


EXPECTED = {
    # The vehicle's own duration back from FCON's ignition-off; FCON's first ON
    # poll can be minutes after the drive began.
    "start_time": T0 + timedelta(minutes=25) - timedelta(seconds=1510),
    "end_time": T0 + timedelta(minutes=25), "duration": 1510.0,
    "distance": 12.6, "energy_consumed": 2.4, "efficiency": 5.25,
    "odometer_start": 1000.0, "odometer_end": 1013.0,
    # The three temperatures of Ford's trip record.
    "ambient_temp": 23.0, "cabin_temp": 21.0, "outside_air_temp": 24.0,
    "charge_regenerated": 2.0, "range_regenerated": 3.0,
    "brake_torque": 500.0, "source_system": SourceSystem.HA_FORDPASS,
}


@pytest.mark.db
@pytest.mark.parametrize("order", ["ha_then_fcon", "fcon_then_ha", "fcon_then_ha_record_first"])
async def test_both_orders_give_one_merged_row(db_session, order):
    if order == "ha_then_fcon":
        await _feed_ha(db_session)
        await _feed_fcon(db_session)
    else:
        await _feed_fcon(db_session)
        await _feed_ha(db_session, record_first=order == "fcon_then_ha_record_first")
    [row] = await _trips(db_session)
    got = _snapshot(row)
    trip_id = got.pop("trip_id")
    assert got == EXPECTED
    # The id of Ford's own trip record, whoever came first.
    assert trip_id == compute_trip_id(DEVICE, KEYOFF)


@pytest.mark.db
async def test_rerunning_either_source_is_idempotent(db_session):
    await _feed_fcon(db_session)
    await _feed_ha(db_session)
    [before] = await _trips(db_session)
    snap = _snapshot(before)
    for p in FCON_DRIVE:
        await fcon_adapter.process_sample("telemetry", p, db_session, FCON)
    await _refeed_ha(db_session)
    [after] = await _trips(db_session)
    assert _snapshot(after) == snap


@pytest.mark.db
async def test_protected_row_is_left_alone(db_session):
    manual = await TripFactory.create(
        db_session, device_id=DEVICE, source_system="csv_import",
        start_time=T0, end_time=T0 + timedelta(minutes=25), duration=1500.0,
        distance=12.5, energy_consumed=2.5, efficiency=5.0,
    )
    await db_session.flush()
    await _feed_fcon(db_session)
    await _feed_ha(db_session)
    rows = await _trips(db_session)
    assert [r.id for r in rows] == [manual.id]
    assert _f(rows[0].distance) == 12.5 and rows[0].brake_torque is None
    assert rows[0].source_system == "csv_import"


@pytest.mark.db
async def test_different_drives_stay_separate(db_session):
    # Ended together, but began half an hour apart: not the same drive.
    await TripFactory.create(
        db_session, device_id=DEVICE, source_system=SourceSystem.HA_FORDPASS, trip_id=uuid.uuid4(),
        start_time=T0 - timedelta(minutes=30), end_time=T0 + timedelta(minutes=25),
        duration=3300.0, distance=40.0, energy_consumed=8.0,
    )
    await db_session.flush()
    await _feed_fcon(db_session)
    assert len(await _trips(db_session)) == 2


@pytest.mark.unit
def test_precedence_table_documents_every_field():
    assert all(rule.winner in (SourceSystem.HA_FORDPASS, SourceSystem.FCON) and rule.why for rule in PRECEDENCE.values())


@pytest.mark.unit
def test_merge_fills_nulls_and_applies_winner():
    current = {"distance": 13.0, "energy_consumed": None, "cabin_temp": None, "duration": 1510.0}
    incoming = {"distance": 12.6, "energy_consumed": 2.4, "cabin_temp": 21.0, "duration": 1500.0}
    # FCON arriving onto an HA row: HA keeps distance and duration.
    changes = merge_changes({**current, "distance": 12.6}, {**incoming, "distance": 13.0}, SourceSystem.FCON)
    assert "distance" not in changes
    assert "duration" not in changes
    assert changes["energy_consumed"] == 2.4
    assert changes["efficiency"] == 5.25


@pytest.mark.unit
@pytest.mark.parametrize(
    ("ha_km", "stored", "warns"),
    [
        (12.6, 12.6, False),  # within the ±1 km odometer rounding: HA's decimals kept
        (13.0 * 1.609344, 13.0, True),  # km/miles twin: never stored
        (15.5, 13.0, True),  # any other disagreement
    ],
)
@pytest.mark.parametrize("fcon_first", [True, False])
def test_fcon_odometer_checks_ha_distance(ha_km, stored, warns, fcon_first, caplog):
    fcon = {"distance": 13.0, "odometer_start": 1000.0, "odometer_end": 1013.0,
            "energy_consumed": 2.6, "device_id": DEVICE}
    ha = {"distance": ha_km, "energy_consumed": 2.4, "device_id": DEVICE}
    with caplog.at_level("WARNING", logger="lightningrod.pipeline.trips"):
        if fcon_first:
            merged = {**fcon, **merge_changes(fcon, ha, SourceSystem.HA_FORDPASS)}
        else:
            merged = {**ha, **merge_changes(ha, fcon, SourceSystem.FCON)}
    assert merged["distance"] == pytest.approx(stored)
    assert merged["efficiency"] == round(stored / 2.4, 3)
    warnings = [r for r in caplog.records if "disagreement" in r.getMessage()]
    assert bool(warnings) is warns
    if warns:
        assert f"{ha_km:.3f}" in warnings[0].getMessage()


@pytest.mark.db
@pytest.mark.parametrize("ha_first", [True, False])
async def test_ha_twin_distance_is_never_stored(db_session, ha_first):
    """A trip record whose km were converted a second time loses to the odometer."""

    async def ha():
        await _feed_ha(db_session, distance=13.0 * 1.609344)

    steps = (ha, lambda: _feed_fcon(db_session))
    for step in steps if ha_first else reversed(steps):
        await step()
    [row] = await _trips(db_session)
    assert float(row.distance) == 13.0
    assert float(row.efficiency) == round(13.0 / 2.4, 3)
