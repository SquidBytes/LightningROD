"""upsert_session: one row per charge, with the place taken from the approved location."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from db.models.charging_session import EVChargingSession
from db.models.reference import EVChargerStall, EVLocationLookup
from tests.factories.battery import BatteryStatusFactory
from tests.factories.locations import LocationFactory, LocationLookupFactory
from tests.factories.networks import NetworkFactory
from tests.factories.sessions import ChargingSessionFactory
from tests.factories.vehicle_status import VehicleStatusFactory
from web.services.pipeline.observation import SessionObservation
from web.services.pipeline.sessions import upsert_session
from web.util.timestamps import utc

pytestmark = pytest.mark.db

DEVICE = "your_vin_000000001"
START = datetime(2026, 8, 24, 20, 0, tzinfo=UTC)
END = START + timedelta(hours=2)


def _ha(**overrides) -> SessionObservation:
    values = {
        "session_start_utc": START, "session_end_utc": END, "energy_kwh": 10.0,
        "start_soc": 40.0, "end_soc": 50.0, "charge_type": "AC",
    }
    name, network = overrides.pop("location_name", None), overrides.pop("network_name", None)
    return SessionObservation(
        DEVICE, END, {**values, **overrides}, "ha_fordpass", name, network, is_source_record=True
    )


def _fcon(**overrides) -> SessionObservation:
    values = {
        "session_start_utc": START + timedelta(minutes=5), "session_end_utc": END,
        "energy_kwh": 10.4, "start_soc": 41.0, "end_soc": 50.0, "charging_voltage": 240.0,
    }
    name = overrides.pop("location_name", None)
    return SessionObservation(DEVICE, END, {**values, **overrides}, "fcon", name)


async def _sessions(db):
    return (
        await db.execute(select(EVChargingSession).where(EVChargingSession.device_id == DEVICE))
    ).scalars().all()


async def test_new_charge_is_inserted_and_stamped_from_the_observation(db_session):
    await upsert_session(db_session, _fcon())

    (session,) = await _sessions(db_session)
    assert session.source_system == "fcon"
    assert utc(session.recorded_at) == END
    assert utc(session.original_timestamp) == START + timedelta(minutes=5)
    assert session.is_complete is True
    assert session.energy_kwh == 10.4


async def test_same_source_again_refreshes_measurements_but_keeps_the_users_place(db_session):
    await upsert_session(db_session, _fcon(location_name="Truck name"))
    (session,) = await _sessions(db_session)
    session.location_name = "Renamed by user"

    await upsert_session(db_session, _fcon(energy_kwh=10.6, location_name="Truck name"))

    (session,) = await _sessions(db_session)
    assert session.energy_kwh == 10.6
    assert session.location_name == "Renamed by user"


@pytest.mark.parametrize("order", [(_ha, _fcon), (_fcon, _ha)], ids=["ha-first", "fcon-first"])
async def test_two_sources_merge_into_one_row_in_either_order(db_session, order):
    """Starts 5 minutes apart and energy within 10% count as the same charge."""
    for make in order:
        await upsert_session(db_session, make())

    (session,) = await _sessions(db_session)
    assert session.source_system == "ha_fordpass"
    # Home Assistant carries Ford's own charge log.
    assert (utc(session.session_start_utc), session.energy_kwh, session.start_soc) == (START, 10.0, 40.0)
    # Only FordConnect reads charger volts.
    assert session.charging_voltage == 240.0


@pytest.mark.parametrize("order", [("ha", "fcon"), ("fcon", "ha")])
async def test_overlapping_charges_are_one_session_whatever_the_energy(db_session, order):
    """Ford's log counts energy at the charger, the estimate in the pack."""
    observations = {"ha": _ha(energy_kwh=13.0), "fcon": _fcon(energy_kwh=10.0)}
    for name in order:
        await upsert_session(db_session, observations[name])

    (session,) = await _sessions(db_session)
    assert (session.energy_kwh, session.charging_voltage) == (13.0, 240.0)


async def test_two_sources_reporting_back_to_back_charges_stay_two_sessions(db_session):
    """Close starts and equal energy do not make one charge when the times are apart."""
    ten = timedelta(minutes=10)
    await upsert_session(db_session, _ha(session_end_utc=START + ten))
    await upsert_session(
        db_session,
        _fcon(session_start_utc=START + 2 * ten, session_end_utc=START + 3 * ten, energy_kwh=10.0),
    )

    assert len(await _sessions(db_session)) == 2


async def test_the_session_sharing_the_most_time_is_the_same_charge(db_session):
    """The first charge's start is nearer, but only its last minute overlaps."""
    def at(minutes):
        return START + timedelta(minutes=minutes)

    await upsert_session(db_session, _fcon(session_start_utc=at(-5), session_end_utc=at(1)))
    await upsert_session(db_session, _fcon(session_start_utc=at(20), session_end_utc=END))
    await upsert_session(db_session, _ha())

    sessions = {s.source_system: s for s in await _sessions(db_session)}
    assert len(sessions) == 2
    assert utc(sessions["fcon"].session_start_utc) == at(-5)
    assert utc(sessions["ha_fordpass"].session_start_utc) == START


async def test_without_an_end_time_start_and_energy_decide(db_session):
    await upsert_session(db_session, _ha(session_end_utc=None))
    await upsert_session(db_session, _fcon())
    assert len(await _sessions(db_session)) == 1

    await upsert_session(db_session, _fcon(
        session_start_utc=START - timedelta(minutes=20),
        session_end_utc=START - timedelta(minutes=10), energy_kwh=20.0,
    ))
    assert len(await _sessions(db_session)) == 2


@pytest.mark.parametrize("protected_source", ["manual_entry", "csv_import"])
async def test_an_estimate_that_repeats_a_users_session_is_not_written(db_session, protected_source):
    await ChargingSessionFactory.create(
        db_session, device_id=DEVICE, source_system=protected_source,
        session_start_utc=START + timedelta(minutes=2), energy_kwh=10.0, start_soc=30.0,
    )

    assert await upsert_session(db_session, _fcon()) is None

    (session,) = await _sessions(db_session)
    assert (session.source_system, session.start_soc) == (protected_source, 30.0)


@pytest.mark.parametrize("protected_source", ["manual_entry", "csv_import"])
async def test_a_sources_own_record_is_stored_beside_a_users_session_and_flagged(
    db_session, protected_source
):
    """The user's row is never changed; the review queue settles the pair."""
    theirs = await ChargingSessionFactory.create(
        db_session, device_id=DEVICE, source_system=protected_source,
        session_start_utc=START + timedelta(minutes=2), energy_kwh=10.0, start_soc=30.0,
    )

    ours = await upsert_session(db_session, _ha())

    assert (theirs.source_system, theirs.start_soc, theirs.needs_review) == (protected_source, 30.0, False)
    assert (ours.duplicate_of_id, ours.needs_review, ours.review_type) == (theirs.id, True, "duplicate")
    assert len(await _sessions(db_session)) == 2


async def test_a_flagged_duplicate_delivered_again_stays_one_flagged_row(db_session):
    theirs = await ChargingSessionFactory.create(
        db_session, device_id=DEVICE, source_system="manual_entry",
        session_start_utc=START, energy_kwh=10.0,
    )

    await upsert_session(db_session, _ha())
    ours = await upsert_session(db_session, _ha())

    assert len(await _sessions(db_session)) == 2
    assert (ours.duplicate_of_id, ours.needs_review) == (theirs.id, True)


async def test_the_same_source_reporting_a_charge_a_few_minutes_off_is_one_session(db_session):
    """Start within 30 minutes and energy within 10% is the same charge, as across sources."""
    await upsert_session(db_session, _ha())
    await upsert_session(db_session, _ha(session_start_utc=START + timedelta(minutes=10), energy_kwh=10.3))

    (session,) = await _sessions(db_session)
    assert (utc(session.session_start_utc), session.energy_kwh) == (START, 10.0)


async def test_a_sources_own_record_delivered_again_leaves_the_users_edits_alone(db_session):
    """A finished charge log never changes, and a reconnect re-sends it."""
    session = await upsert_session(db_session, _ha())
    session.energy_kwh, session.start_soc, session.end_soc = 32.0, 35.0, None

    await upsert_session(db_session, _ha())

    (session,) = await _sessions(db_session)
    assert (session.energy_kwh, session.start_soc, session.end_soc) == (32.0, 35.0, 50.0)


async def test_two_short_estimated_charges_minutes_apart_stay_two_sessions(db_session):
    await upsert_session(db_session, _fcon(energy_kwh=5.0))
    await upsert_session(
        db_session, _fcon(session_start_utc=START + timedelta(minutes=20), energy_kwh=5.2)
    )

    assert sorted(s.energy_kwh for s in await _sessions(db_session)) == [5.0, 5.2]


async def test_temperatures_come_from_the_status_rows_nearest_the_charge(db_session):
    """Never from whatever was read last: a backfilled charge gets its own day's weather."""
    for at, battery, outside in (
        (START - timedelta(minutes=4), 18.0, 9.0),
        (END + timedelta(minutes=2), 27.0, 12.0),
        (END + timedelta(days=30), 35.0, 30.0),
    ):
        await BatteryStatusFactory.create(
            db_session, device_id=DEVICE, recorded_at=at, hv_battery_temperature=battery,
        )
        await VehicleStatusFactory.create(
            db_session, device_id=DEVICE, recorded_at=at, outside_temperature=outside,
        )

    await upsert_session(db_session, _ha())

    (session,) = await _sessions(db_session)
    assert (session.battery_temp_start, session.battery_temp_end) == (18.0, 27.0)
    assert (session.ambient_temp_start, session.ambient_temp_end) == (9.0, 12.0)


async def test_a_charge_with_no_status_rows_near_it_has_no_temperatures(db_session):
    await BatteryStatusFactory.create(
        db_session, device_id=DEVICE, recorded_at=START - timedelta(hours=6),
        hv_battery_temperature=18.0,
    )

    await upsert_session(db_session, _ha())

    (session,) = await _sessions(db_session)
    assert (session.battery_temp_start, session.battery_temp_end) == (None, None)


async def test_temperatures_the_source_measured_itself_are_kept(db_session):
    await BatteryStatusFactory.create(
        db_session, device_id=DEVICE, recorded_at=START, hv_battery_temperature=18.0,
    )

    await upsert_session(db_session, _fcon(battery_temp_start=21.5))

    (session,) = await _sessions(db_session)
    assert session.battery_temp_start == 21.5


async def test_the_sources_network_tags_the_session_and_a_place_that_has_none(db_session):
    place = await LocationLookupFactory.create(
        db_session, latitude=10.0, longitude=20.0, network_id=None, is_verified=False,
        source_system="ha_fordpass",
    )

    await upsert_session(db_session, _ha(latitude=10.0, longitude=20.0, network_name="ExampleNet"))

    (session,) = await _sessions(db_session)
    assert session.network_id is not None
    assert (session.location_id, place.network_id) == (place.id, session.network_id)


async def test_the_sources_own_record_time_is_kept(db_session):
    logged = END + timedelta(hours=3)

    await upsert_session(db_session, _ha(original_timestamp=logged))

    (session,) = await _sessions(db_session)
    assert utc(session.original_timestamp) == logged


async def test_name_network_and_type_come_from_the_approved_location(db_session):
    network = await NetworkFactory.create(db_session)
    place = await LocationLookupFactory.create(
        db_session, location_name="Home", latitude=10.0, longitude=20.0,
        location_type="home", network_id=network.id, is_verified=True,
    )

    await upsert_session(db_session, _ha(latitude=10.0, longitude=20.0, location_name="Home"))

    (session,) = await _sessions(db_session)
    assert session.location_id == place.id
    assert (session.location_name, session.location_type, session.network_id) == (
        "Home", "home", network.id,
    )


async def test_vehicles_name_is_used_only_when_no_location_resolves(db_session):
    await upsert_session(db_session, _ha(location_name="Truck's name for it"))

    (session,) = await _sessions(db_session)
    assert session.location_id is None
    assert session.location_name == "Truck's name for it"


async def test_verified_location_with_a_different_name_is_not_reused(db_session):
    """Pins today's resolver rule: a renamed place in the vehicle makes a second, unverified location."""
    place = await LocationLookupFactory.create(
        db_session, location_name="Home", latitude=10.0, longitude=20.0, is_verified=True,
    )

    await upsert_session(db_session, _ha(latitude=10.0, longitude=20.0, location_name="Zebra Depot"))

    (session,) = await _sessions(db_session)
    created = await db_session.get(EVLocationLookup, session.location_id)
    assert session.location_id != place.id
    assert (created.location_name, created.is_verified) == ("Zebra Depot", False)


async def _place_with_stalls(db, *stalls: dict) -> EVLocationLookup:
    place = await LocationLookupFactory.create(db, latitude=10.0, longitude=20.0)
    for i, stall in enumerate(stalls):
        db.add(EVChargerStall(location_id=place.id, stall_label=f"S{i}", **stall))
    await db.flush()
    return place


async def test_a_locations_only_stall_fills_the_charger_values(db_session):
    await _place_with_stalls(db_session, {"rated_kw": 11.5, "voltage": 240.0, "amperage": 48.0})

    await upsert_session(db_session, _ha(latitude=10.0, longitude=20.0))

    (session,) = await _sessions(db_session)
    assert (session.charger_rated_kw, session.evse_voltage, session.evse_amperage) == (11.5, 240.0, 48.0)
    assert session.evse_source == "stall_default"


async def test_two_stalls_with_no_default_fill_nothing(db_session):
    await _place_with_stalls(db_session, {"rated_kw": 11.5}, {"rated_kw": 150.0})

    await upsert_session(db_session, _ha(latitude=10.0, longitude=20.0))

    (session,) = await _sessions(db_session)
    assert (session.stall_id, session.charger_rated_kw, session.evse_source) == (None, None, None)


async def test_the_flagged_default_stall_wins_among_several(db_session):
    await _place_with_stalls(db_session, {"rated_kw": 11.5}, {"rated_kw": 150.0, "is_default": True})

    await upsert_session(db_session, _ha(latitude=10.0, longitude=20.0))

    (session,) = await _sessions(db_session)
    assert session.charger_rated_kw == 150.0


async def test_position_zero_zero_is_replaced_by_the_nearest_stored_fix(db_session):
    await LocationFactory.create(
        db_session, device_id=DEVICE, latitude=10.0, longitude=20.0,
        recorded_at=START - timedelta(minutes=3),
    )

    await upsert_session(db_session, _ha(latitude=0.0, longitude=0.0))

    (session,) = await _sessions(db_session)
    assert (session.latitude, session.longitude) == (10.0, 20.0)
    assert session.location_id is not None


async def test_position_zero_zero_with_no_stored_fix_is_left_empty(db_session):
    await upsert_session(db_session, _ha(latitude=0.0, longitude=0.0))

    (session,) = await _sessions(db_session)
    assert (session.latitude, session.longitude, session.location_id) == (None, None, None)
