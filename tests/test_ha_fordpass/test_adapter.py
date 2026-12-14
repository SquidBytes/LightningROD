"""process_event: one Home Assistant state in, rows in the five tables out."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from db.models.battery_status import EVBatteryStatus
from db.models.charging_session import EVChargingSession
from db.models.location import EVLocation
from db.models.trip_metrics import EVTripMetrics
from db.models.vehicle import EVVehicle
from db.models.vehicle_status import EVVehicleStatus
from tests.test_ha_fordpass.states import (
    ACTUAL,
    DEVICE,
    IMPERIAL,
    METRIC,
    charge_history_state,
    charge_log_state,
    deliver,
    entity_id,
    events_state,
    metrics_state,
)
from web.services.sources.ford.ha_fordpass import adapter, parser
from web.util.timestamps import utc

pytestmark = pytest.mark.db

T0 = datetime(2026, 8, 30, 7, 48, tzinfo=UTC)


def _at(minutes: float) -> datetime:
    return T0 + timedelta(minutes=minutes)


async def _all(db, model):
    return (await db.execute(select(model).where(model.device_id == DEVICE))).scalars().all()


async def _drive(db, ctx=METRIC, **off_values):
    """Parked, a 13 km drive in 41 minutes, switched off."""
    for minutes, ignition, odometer, values in (
        (-5, "OFF", 1000.0, {}),
        (0, "ON", 1000.0, {"xevBatteryEnergyRemaining": 80.0}),
        (20, "ON", 1006.0, {"xevBatteryEnergyRemaining": 78.9}),
        (41, "OFF", 1013.0, {"xevBatteryEnergyRemaining": 77.5, **off_values}),
    ):
        await deliver(db, "metrics", metrics_state(_at(minutes), ignition, odometer, **values), ctx)


# --- trips ---------------------------------------------------------------------


async def test_a_drive_seen_only_on_metrics_is_one_trip(db_session):
    """Ford freezes its trip record for most drives; ignition and odometer never lie."""
    await _drive(db_session)

    (trip,) = await _all(db_session, EVTripMetrics)
    assert trip.source_system == "ha_fordpass"
    assert (utc(trip.start_time), utc(trip.end_time)) == (_at(0), _at(41))
    assert (trip.distance, trip.odometer_start, trip.odometer_end) == (13.0, 1000.0, 1013.0)
    assert trip.energy_consumed == 2.5


async def test_more_readings_while_parked_make_no_more_trips(db_session):
    await _drive(db_session)

    for minutes in (45, 60, 600):
        await deliver(db_session, "metrics", metrics_state(_at(minutes), "OFF", 1013.0))

    assert len(await _all(db_session, EVTripMetrics)) == 1


async def test_the_same_switch_off_delivered_again_is_the_same_trip(db_session):
    await _drive(db_session)

    await adapter.ingest_event(
        entity_id("metrics"), metrics_state(_at(41), "OFF", 1013.0, xevBatteryEnergyRemaining=77.5),
        METRIC, db_session,
    )

    assert len(await _all(db_session, EVTripMetrics)) == 1


async def test_a_parked_reading_that_missed_the_archive_leaves_the_trip_alone(db_session):
    """An archive fault must not stretch the last drive to the next reading."""
    await _drive(db_session)

    await adapter.ingest_event(
        entity_id("metrics"), metrics_state(_at(120), "OFF", 1013.0, outsideTemperature=30.0),
        METRIC, db_session,
    )

    (trip,) = await _all(db_session, EVTripMetrics)
    assert (utc(trip.end_time), trip.duration) == (_at(41), 41 * 60)


async def test_a_switch_off_that_missed_the_archive_still_ends_the_drive(db_session):
    for minutes, ignition, odometer in ((-5, "OFF", 1000.0), (0, "ON", 1000.0), (20, "ON", 1006.0)):
        await deliver(db_session, "metrics", metrics_state(_at(minutes), ignition, odometer))

    await adapter.ingest_event(
        entity_id("metrics"), metrics_state(_at(41), "OFF", 1013.0), METRIC, db_session
    )

    (trip,) = await _all(db_session, EVTripMetrics)
    assert (utc(trip.end_time), trip.distance) == (_at(41), 13.0)


async def test_a_reading_without_the_ignition_does_not_end_a_drive(db_session):
    await deliver(db_session, "metrics", metrics_state(_at(-5), "OFF", 1000.0))
    await deliver(db_session, "metrics", metrics_state(_at(0), "ON", 1000.0))
    partial = metrics_state(_at(10), "ON", 1004.0)
    del partial["attributes"]["ignitionStatus"]
    await deliver(db_session, "metrics", partial)
    await deliver(db_session, "metrics", metrics_state(_at(41), "OFF", 1013.0))

    (trip,) = await _all(db_session, EVTripMetrics)
    assert (utc(trip.start_time), trip.distance) == (_at(0), 13.0)


async def test_regen_read_at_switch_off_lands_on_the_trip_just_driven(db_session):
    await _drive(db_session, tripXevBatteryRangeRegenerated=3.5, tripXevBatteryChargeRegenerated=2.0)

    (trip,) = await _all(db_session, EVTripMetrics)
    assert (trip.range_regenerated, trip.charge_regenerated) == (3.5, 2.0)


async def test_fords_trip_record_adds_its_detail_to_the_trip(db_session):
    await _drive(db_session)

    await deliver(db_session, "events", events_state(_at(41.2), sent=_at(43)))

    (trip,) = await _all(db_session, EVTripMetrics)
    assert (trip.distance, trip.energy_consumed, trip.duration) == (13.4, 2.4, 2470)
    assert (trip.cabin_temp, trip.outside_air_temp) == (21, 24)
    # Ignition-off stays the end.
    assert utc(trip.end_time) == _at(41)


async def test_a_trip_record_that_arrives_before_the_switch_off_still_joins_the_trip(db_session):
    """Home Assistant sends one event per entity in no fixed order."""
    for minutes, ignition, odometer, energy in ((-5, "OFF", 1000.0, 80.0), (0, "ON", 1000.0, 80.0)):
        await deliver(db_session, "metrics", metrics_state(
            _at(minutes), ignition, odometer, xevBatteryEnergyRemaining=energy,
        ))
    await deliver(db_session, "events", events_state(_at(41.2), sent=_at(41.3)))
    assert await _all(db_session, EVTripMetrics) == []

    await deliver(db_session, "metrics", metrics_state(
        _at(41), "OFF", 1013.0, xevBatteryEnergyRemaining=77.5,
    ))

    (trip,) = await _all(db_session, EVTripMetrics)
    assert (trip.distance, trip.energy_consumed, trip.cabin_temp) == (13.4, 2.4, 21)


async def test_fords_trip_record_alone_makes_no_trip(db_session):
    """One frozen record arrived 187 times in 12 days; it describes a drive long gone."""
    await deliver(db_session, "events", events_state(_at(-9000), sent=_at(50)))

    assert await _all(db_session, EVTripMetrics) == []


async def test_a_stale_trip_record_does_not_touch_todays_trip(db_session):
    await _drive(db_session)

    await deliver(db_session, "events", events_state(_at(-9000), sent=_at(43), distance=11.0))

    (trip,) = await _all(db_session, EVTripMetrics)
    assert trip.distance == 13.0


# --- status and position ---------------------------------------------------------


async def test_status_rows_carry_the_reading_time_not_the_delivery_time(db_session):
    """A reconnect re-sends states hours old; they keep their own time."""
    state = metrics_state(_at(0), "OFF", 1000.0)
    state["last_updated"] = _at(600).isoformat()

    await deliver(db_session, "metrics", state)

    (battery,) = await _all(db_session, EVBatteryStatus)
    (vehicle,) = await _all(db_session, EVVehicleStatus)
    assert (utc(battery.recorded_at), utc(vehicle.recorded_at)) == (_at(0), _at(0))
    assert (battery.source_system, vehicle.odometer) == ("ha_fordpass", 1000.0)


async def test_the_same_reading_delivered_twice_is_one_row_per_table(db_session):
    for _ in range(2):
        await adapter.ingest_event(
            entity_id("metrics"), metrics_state(_at(0), "OFF", 1000.0, position=ACTUAL), METRIC, db_session
        )

    for model in (EVBatteryStatus, EVVehicleStatus, EVLocation):
        assert len(await _all(db_session, model)) == 1


async def test_a_measured_position_is_stored_with_its_own_time(db_session):
    await deliver(db_session, "metrics", metrics_state(_at(0), "OFF", 1000.0, position=ACTUAL))

    (fix,) = await _all(db_session, EVLocation)
    assert (fix.latitude, fix.longitude, utc(fix.recorded_at)) == (10.0, 20.0, _at(0))


async def test_the_first_state_for_a_vehicle_creates_it(db_session):
    await deliver(db_session, "metrics", metrics_state(_at(0), "OFF", 1000.0))

    vehicle = await db_session.scalar(select(EVVehicle).where(EVVehicle.device_id == DEVICE))
    assert vehicle is not None


@pytest.mark.parametrize("slug", ["soc", "elveh", "odometer", "outsidetemp", "lastrefresh", "gps"])
async def test_entities_that_only_repeat_metrics_are_not_read(db_session, slug):
    state = {"state": "80", "attributes": {"unit_of_measurement": "mi", "batteryRange": 200}}

    assert await adapter.ingest_event(entity_id(slug), state, METRIC, db_session) == []

    assert await _all(db_session, EVBatteryStatus) == []
    assert await db_session.scalar(select(EVVehicle).where(EVVehicle.device_id == DEVICE)) is None


# --- charge sessions --------------------------------------------------------------


async def _charge(db, ctx=METRIC, *, charging: str = "IN_PROGRESS", begin: float = 0):
    """Plugged in for two hours, 50 to 80 kWh in the pack, then unplugged."""
    for minutes, plug, energy, soc in (
        (-5, "DISCONNECTED", 50.0, 40.0),
        (0, "CONNECTED", 50.0, 40.0),
        (60, "CONNECTED", 65.0, 60.0),
        (120, "CONNECTED", 80.0, 80.0),
        (125, "DISCONNECTED", 80.0, 80.0),
    ):
        await deliver(db, "metrics", metrics_state(
            _at(begin + minutes), "OFF", 1000.0, xevPlugChargerStatus=plug,
            xevBatteryChargeDisplayStatus=charging if plug == "CONNECTED" else "NOT_READY",
            xevBatteryEnergyRemaining=energy, xevBatteryStateOfCharge=soc,
        ), ctx)


async def test_an_unplug_writes_the_charge_from_the_metrics_readings(db_session):
    await _charge(db_session)

    (session,) = await _all(db_session, EVChargingSession)
    assert (utc(session.session_start_utc), utc(session.session_end_utc)) == (_at(0), _at(125))
    assert (session.energy_kwh, session.start_soc, session.end_soc) == (30.0, 40, 80)
    assert (session.source_system, session.is_source_record) == ("ha_fordpass", False)


async def test_plugging_in_without_charging_is_no_session(db_session):
    await _charge(db_session, charging="NOT_READY")

    assert await _all(db_session, EVChargingSession) == []


async def test_fords_charge_log_refines_the_session_the_readings_made(db_session):
    await _charge(db_session)

    log = charge_log_state(_at(2), energy=31.2, sent=_at(130))
    await deliver(db_session, "energytransferlogentry", log)

    (session,) = await _all(db_session, EVChargingSession)
    assert (utc(session.session_start_utc), session.energy_kwh) == (_at(2), 31.2)
    assert (session.plug_status, session.is_source_record) == ("DISCONNECTED", True)

    # Once refined, the log arriving again only fills gaps.
    session.energy_kwh, session.end_soc = 29.0, None
    await deliver(db_session, "energytransferlogentry", {**log, "last_updated": _at(140).isoformat()})

    (session,) = await _all(db_session, EVChargingSession)
    assert (session.energy_kwh, session.end_soc) == (29.0, 80)


async def test_the_log_refines_it_whatever_energy_the_readings_made_of_it(db_session):
    """The log counts energy at the charger, the readings in the pack."""
    await _charge(db_session)

    await deliver(db_session, "energytransferlogentry", charge_log_state(_at(2), energy=36.0, sent=_at(130)))

    (session,) = await _all(db_session, EVChargingSession)
    assert (session.energy_kwh, session.is_source_record) == (36.0, True)


async def test_a_charge_that_follows_a_refined_one_is_its_own_session(db_session):
    """A short charge, its log, then a second charge minutes later."""
    await deliver(db_session, "energytransferlogentry", charge_log_state(_at(-20), hours=0.1, energy=1.1, sent=_at(-12)))

    await _charge(db_session)

    first, second = sorted(await _all(db_session, EVChargingSession), key=lambda s: s.session_start_utc)
    assert (first.energy_kwh, first.is_source_record) == (1.1, True)
    assert (utc(second.session_start_utc), second.energy_kwh, second.is_source_record) == (_at(0), 30.0, False)


async def test_the_log_refines_a_session_whose_start_the_readings_missed(db_session):
    """Offline at plug-in: the readings begin an hour into the charge Ford logged."""
    await _charge(db_session, begin=60)

    await deliver(db_session, "energytransferlogentry", charge_log_state(_at(2), hours=3, sent=_at(190)))

    (session,) = await _all(db_session, EVChargingSession)
    assert (utc(session.session_start_utc), session.is_source_record) == (_at(2), True)


async def test_an_unplug_the_archive_never_stored_closes_nothing(db_session):
    """Archive switched off mid-charge: later readings must not close it again and again."""
    await _charge(db_session)
    (session,) = await _all(db_session, EVChargingSession)

    for minutes in (300, 600):
        await adapter.ingest_event(
            entity_id("metrics"),
            metrics_state(_at(minutes), "OFF", 1000.0, xevPlugChargerStatus="DISCONNECTED"),
            METRIC, db_session,
        )

    (session,) = await _all(db_session, EVChargingSession)
    assert utc(session.session_end_utc) == _at(125)


async def test_a_record_the_user_set_aside_for_their_own_session_stays_away(db_session):
    mine = EVChargingSession(
        device_id=DEVICE, source_system="manual_entry", session_start_utc=_at(0),
        energy_kwh=30.0, energy_transfer_log_id="entry-0",
    )
    db_session.add(mine)
    await db_session.flush()

    await deliver(db_session, "etl", charge_history_state(charge_log_state(_at(0))))

    assert [s.source_system for s in await _all(db_session, EVChargingSession)] == ["manual_entry"]

async def test_the_charge_history_refines_it_too_and_names_it(db_session):
    await _charge(db_session)

    await deliver(db_session, "etl", charge_history_state(charge_log_state(_at(2), energy=31.2)))

    (session,) = await _all(db_session, EVChargingSession)
    assert (session.energy_kwh, session.energy_transfer_log_id) == (31.2, "entry-0")
    assert session.is_source_record


async def test_readings_that_follow_fords_log_only_fill_its_gaps(db_session):
    """Home Assistant was offline for the charge; the log was there on reconnect."""
    await deliver(db_session, "energytransferlogentry", charge_log_state(_at(2), energy=31.2, sent=_at(-10)))

    await _charge(db_session)

    (session,) = await _all(db_session, EVChargingSession)
    assert (utc(session.session_start_utc), session.energy_kwh) == (_at(2), 31.2)
    assert session.plug_status == "DISCONNECTED"


async def test_replaying_trips_only_writes_no_session(db_session):
    await _charge(db_session)
    for session in await _all(db_session, EVChargingSession):
        await db_session.delete(session)
    await db_session.flush()

    await adapter.ingest_event(
        entity_id("metrics"),
        metrics_state(_at(125), "OFF", 1000.0, xevPlugChargerStatus="DISCONNECTED"),
        METRIC, db_session, trips_only=True,
    )

    assert await _all(db_session, EVChargingSession) == []


async def test_the_charge_log_is_one_session_however_often_it_arrives(db_session):
    for sent in (125, 130, 600):
        await deliver(db_session, "energytransferlogentry", charge_log_state(_at(0), sent=_at(sent)))

    (session,) = await _all(db_session, EVChargingSession)
    assert (session.energy_kwh, session.start_soc, session.end_soc) == (30.0, 40, 80)
    assert (session.charge_type, session.charging_kw) == ("AC", 9.0)
    assert (utc(session.session_start_utc), utc(session.recorded_at)) == (_at(0), _at(120))


async def test_the_charge_history_adds_only_the_charges_not_yet_stored(db_session):
    """The newest charge arrives on both entities; the older two only in the history."""
    newest = charge_log_state(_at(3000))
    await deliver(db_session, "energytransferlogentry", newest)
    history = charge_history_state(newest, charge_log_state(_at(1500)), charge_log_state(_at(0)))

    for sent in (3200, 3300):
        await deliver(db_session, "etl", {**history, "last_updated": _at(sent).isoformat()})

    sessions = sorted(await _all(db_session, EVChargingSession), key=lambda s: s.session_start_utc)
    assert [utc(s.session_start_utc) for s in sessions] == [_at(0), _at(1500), _at(3000)]
    assert {s.energy_kwh for s in sessions} == {30.0}
    # The newest was stored from the entity that carries no id.
    assert [s.energy_transfer_log_id for s in sessions] == ["entry-2", "entry-1", "entry-0"]


async def test_fords_id_finds_a_charge_whose_start_has_moved(db_session):
    history = charge_history_state(charge_log_state(_at(0)))
    await deliver(db_session, "etl", history)
    (session,) = await _all(db_session, EVChargingSession)
    session.session_start_utc = _at(-300)

    await deliver(db_session, "etl", {**history, "last_updated": _at(500).isoformat()})

    (session,) = await _all(db_session, EVChargingSession)
    assert utc(session.session_start_utc) == _at(-300)


async def test_the_charge_history_fills_gaps_and_keeps_what_is_stored(db_session):
    await deliver(db_session, "energytransferlogentry", charge_log_state(_at(0), energy=30.0))
    (session,) = await _all(db_session, EVChargingSession)
    session.end_soc, session.edited_fields = None, ["energy_kwh"]
    session.energy_kwh = 31.5

    await deliver(db_session, "etl", charge_history_state(charge_log_state(_at(0), energy=30.0)))

    (session,) = await _all(db_session, EVChargingSession)
    assert (session.energy_kwh, session.end_soc, session.start_soc) == (31.5, 80, 40)


async def test_a_backfilled_session_takes_the_temperature_of_its_own_day(db_session):
    """The charge log has no temperature; it is never today's reading."""
    await deliver(db_session, "metrics", metrics_state(
        _at(1), "OFF", 1000.0, xevBatteryTemperature=18.0, outsideTemperature=9.0,
    ))
    await deliver(db_session, "metrics", metrics_state(
        _at(40000), "OFF", 1500.0, xevBatteryTemperature=35.0, outsideTemperature=30.0,
    ))

    await deliver(db_session, "energytransferlogentry", charge_log_state(_at(0), sent=_at(40001)))

    (session,) = await _all(db_session, EVChargingSession)
    assert (session.battery_temp_start, session.ambient_temp_start) == (18.0, 9.0)
    assert (session.battery_temp_end, session.ambient_temp_end) == (None, None)


async def test_two_connections_to_one_vehicle_each_read_in_their_own_units(db_session):
    """One Home Assistant in miles and one in km, same truck: 64 mi and 103 km are one charge."""
    await deliver(db_session, "energytransferlogentry", charge_log_state(_at(0), distance_added=64), IMPERIAL)
    (session,) = await _all(db_session, EVChargingSession)
    assert session.distance_added == pytest.approx(103, abs=0.01)

    await deliver(db_session, "energytransferlogentry", charge_log_state(_at(0), sent=_at(125), distance_added=103), METRIC)
    for ctx in (IMPERIAL, METRIC):
        await adapter.ingest_event(
            entity_id("metrics"), metrics_state(_at(0), "OFF", 1000.0), ctx, db_session
        )

    (session,) = await _all(db_session, EVChargingSession)
    assert session.distance_added == pytest.approx(103, abs=0.01)
    assert len(await _all(db_session, EVVehicleStatus)) == 1


# --- failures ---------------------------------------------------------------------


async def test_a_failure_is_undone_and_never_raised(db_session, monkeypatch, caplog):
    async def explode(*_args, **_kwargs):
        raise RuntimeError(f"cannot write {DEVICE}")

    monkeypatch.setattr(adapter, "record_position", explode)
    state = metrics_state(_at(0), "OFF", 1000.0, position=ACTUAL)

    assert await adapter.process_event(entity_id("metrics"), state, METRIC, db_session) is None

    assert await _all(db_session, EVBatteryStatus) == []
    assert DEVICE not in caplog.text and DEVICE[-4:] in caplog.text
    # The session is still usable for the next event.
    monkeypatch.undo()
    assert await adapter.process_event(entity_id("metrics"), state, METRIC, db_session)
    assert len(await _all(db_session, EVBatteryStatus)) == 1


async def test_a_state_home_assistant_removed_is_ignored(db_session):
    assert await adapter.process_event(entity_id("metrics"), None, METRIC, db_session) == []


def test_the_adapter_publishes_the_parsers_map():
    assert adapter.DATA_MAP is parser.DATA_MAP
