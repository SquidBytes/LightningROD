"""Charge sessions from Ford's charge log: their columns, temperatures, place and network."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from db.models.charging_session import EVChargingSession
from db.models.reference import (
    EVChargerStall,
    EVChargingNetwork,
    EVLocationGPSAlias,
    EVLocationLookup,
)
from tests.test_ha_fordpass.states import DEVICE, IMPERIAL, deliver, metrics_state
from tests.test_ha_sim.simulator import make_charging_session_event
from web.services.sources.ford.ha_fordpass import adapter
from web.util.timestamps import utc

pytestmark = [pytest.mark.ha_sim, pytest.mark.db]

START = datetime(2026, 4, 1, 12, 0, tzinfo=UTC)
# Where the simulator's charge log says the vehicle charged.
LATITUDE, LONGITUDE = 38.9072, -77.0369


async def _charge(db, **log) -> EVChargingSession:
    """Ingest one charge log and return the session it wrote."""
    entity_id, state = make_charging_session_event(device_id=DEVICE, start=START, **log)
    await adapter.ingest_event(entity_id, state, IMPERIAL, db)
    return (
        await db.execute(select(EVChargingSession).where(EVChargingSession.device_id == DEVICE))
    ).scalar_one()


async def _location(db, name: str, *, source_system: str, verified: bool, network_id=None):
    location = EVLocationLookup(
        location_name=name, latitude=LATITUDE, longitude=LONGITUDE, network_id=network_id,
        is_verified=verified, source_system=source_system,
    )
    db.add(location)
    await db.flush()
    return location


async def _network(db, name: str) -> EVChargingNetwork:
    network = EVChargingNetwork(network_name=name, is_verified=True)
    db.add(network)
    await db.flush()
    return network


async def _approved_location(db):
    """A location the user reviewed: named, typed, on a network, with a GPS alias."""
    network = await _network(db, "Work")
    location = await _location(
        db, "Riverview Office", source_system="manual", verified=True, network_id=network.id
    )
    location.location_type = "work"
    db.add(EVLocationGPSAlias(
        location_id=location.id, latitude=LATITUDE, longitude=LONGITUDE, source="merge",
    ))
    await db.flush()
    return location, network


async def test_a_charge_log_becomes_a_session(db_session):
    session = await _charge(
        db_session, energy_kwh=32.5, charge_type="DC_FAST", start_soc=15.0, end_soc=80.0,
        duration_seconds=1800.0, max_power_w=150000.0,
    )

    assert (session.energy_kwh, session.charge_type, session.source_system) == (32.5, "DC", "ha_fordpass")
    assert (session.start_soc, session.end_soc, session.max_power) == (15.0, 80.0, 150.0)
    assert utc(session.session_start_utc) == START
    assert utc(session.session_end_utc) == START + timedelta(minutes=30)
    assert session.address == "123 Test St, Washington, DC"


async def test_session_temperatures_are_the_status_readings_nearest_each_end(db_session):
    """The charge log carries no temperature; `ambientTemp` is a stale reading, never used."""
    for minutes, battery, outside in ((1, 18.0, 9.0), (31, 25.0, 12.0)):
        await deliver(db_session, "metrics", metrics_state(
            START + timedelta(minutes=minutes), "OFF", 5000.0,
            xevBatteryTemperature=battery, outsideTemperature=outside, ambientTemp=40.0,
        ), IMPERIAL)

    session = await _charge(db_session, duration_seconds=1800.0)

    assert (session.battery_temp_start, session.ambient_temp_start) == (18.0, 9.0)
    assert (session.battery_temp_end, session.ambient_temp_end) == (25.0, 12.0)


async def test_a_session_with_no_network_inherits_the_known_locations(db_session):
    network = await _network(db_session, "Seeded EA")
    location = await _location(
        db_session, "Pre-Known Station", source_system="ha_fordpass", verified=False,
        network_id=network.id,
    )

    session = await _charge(db_session, network_name="UNKNOWN")

    assert (session.location_id, session.network_id) == (location.id, network.id)


async def test_a_named_network_is_learned_onto_an_unverified_location(db_session):
    network = await _network(db_session, "Learned Net")
    location = await _location(
        db_session, "Untagged Stub", source_system="ha_fordpass", verified=False
    )

    session = await _charge(db_session, network_name="Learned Net")

    assert (session.location_id, session.network_id) == (location.id, network.id)
    await db_session.refresh(location)
    assert location.network_id == network.id


async def test_a_manual_location_does_not_learn_a_network(db_session):
    await _network(db_session, "ManualProtectNet")
    location = await _location(
        db_session, "My Approved Spot", source_system="manual", verified=True
    )

    await _charge(db_session, network_name="ManualProtectNet")

    await db_session.refresh(location)
    assert location.network_id is None


async def test_an_approved_location_keeps_its_name_after_the_vehicle_renames_it(db_session):
    location, network = await _approved_location(db_session)

    session = await _charge(
        db_session, charge_type="AC", network_name="Work network", location_name="Work north"
    )

    assert (session.location_id, session.network_id) == (location.id, network.id)
    assert (session.location_name, session.location_type) == ("Riverview Office", "work")
    assert session.charge_type == "AC"


async def test_the_default_stall_fills_the_charger_values(db_session):
    location, _ = await _approved_location(db_session)
    stall = EVChargerStall(
        location_id=location.id, stall_label="A1", charger_type="L2", rated_kw=11.5,
        voltage=240, amperage=48, is_default=True,
    )
    db_session.add(stall)
    await db_session.flush()

    session = await _charge(db_session, charge_type="AC", network_name="Work")

    assert (session.stall_id, session.evse_source) == (stall.id, "stall_default")
    assert (session.evse_voltage, session.evse_amperage, session.charger_rated_kw) == (240, 48, 11.5)


async def test_a_log_without_a_charger_type_takes_the_stalls(db_session):
    location, _ = await _approved_location(db_session)
    db_session.add(EVChargerStall(
        location_id=location.id, stall_label="A1", charger_type="DCFC", is_default=True,
    ))
    await db_session.flush()

    session = await _charge(db_session, charge_type="", network_name="Work")

    assert session.charge_type == "DC"
