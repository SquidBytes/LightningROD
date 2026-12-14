"""The Home Assistant parsers: one entity state in, observations out. No database."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from web.services.pipeline.context import IngestContext
from web.services.pipeline.observation import (
    Observation,
    PositionObservation,
    SessionObservation,
    TripObservation,
)
from web.services.pipeline.trips import compute_trip_id
from web.services.sources.ford.ha_fordpass.parser import (
    CHARGE_LOG_IGNORED,
    CHARGE_LOG_READ,
    PARSERS,
    parse_charge_history,
    parse_energy_transfer,
    parse_events_entity,
    parse_metrics_entity,
)

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).parent.parent / "fixtures"
DEVICE = "yourvin0001"
METRIC = IngestContext("ha_fordpass", 1, {"length": "km", "temperature": "°C"})
IMPERIAL = IngestContext("ha_fordpass", 1, {"length": "mi", "temperature": "°F"})
KEY_OFF = "2026-10-22T14:56:49Z"


def _events(record: dict | None = None, *, update_time: str | None = KEY_OFF, **state) -> dict:
    trip = {
        "distance_traveled": 11.0, "energy_consumed": 2598, "trip_duration": 1500,
        "ambient_temperature": 15, "cabin_temperature": 21,
        "outside_air_ambient_temperature": 14,
    } if record is None else record
    segment: dict = {"oemData": {"trip_data": {"stringArrayValue": [json.dumps(trip)]}}}
    if update_time is not None:
        segment["updateTime"] = update_time
    return {
        "state": 1,
        "attributes": {"customEvents": {"xev-key-off-trip-segment-data": segment}},
        "last_changed": "2026-11-01T00:00:00+00:00",
        "last_updated": "2026-11-09T08:00:00+00:00",
        **state,
    }


def _charge_log(name: str = "charge_log_numeric") -> dict:
    return json.loads((FIXTURES / "ha_payloads" / f"{name}.json").read_text())


def _paths(value, prefix: str = "") -> set[str]:
    if not isinstance(value, dict):
        return {prefix}
    return {p for k, v in value.items() for p in _paths(v, f"{prefix}.{k}" if prefix else k)}


# --- events: Ford's trip record -------------------------------------------------


def test_trip_record_is_read_in_ford_units():
    (trip,) = parse_events_entity(_events(), DEVICE, IMPERIAL)

    assert isinstance(trip, TripObservation)
    assert trip.values["distance"] == 11.0
    assert trip.values["energy_consumed"] == pytest.approx(2.598)
    assert trip.values["duration"] == 1500
    assert (trip.values["ambient_temp"], trip.values["cabin_temp"], trip.values["outside_air_temp"]) == (15, 21, 14)


def test_trip_ends_at_the_records_own_time_not_when_home_assistant_sent_it():
    (trip,) = parse_events_entity(_events(), DEVICE, METRIC)

    assert trip.values["end_time"] == datetime(2026, 10, 22, 14, 56, 49, tzinfo=UTC)
    assert trip.values["start_time"] == datetime(2026, 10, 22, 14, 31, 49, tzinfo=UTC)


def test_trip_id_is_the_one_existing_rows_already_carry():
    (trip,) = parse_events_entity(_events(), DEVICE, METRIC)

    assert trip.trip_id == compute_trip_id(DEVICE, KEY_OFF)
    assert str(compute_trip_id("VIN123", "2026-04-28T10:00:00Z")) == "d54eb900-788d-5915-a7fd-ba0b39178f7b"


def test_a_record_without_its_own_time_is_not_a_trip():
    assert parse_events_entity(_events(update_time=None), DEVICE, METRIC) == []


@pytest.mark.parametrize(
    "attributes", [{}, {"customEvents": {}}, {"customEvents": {"xev-key-off-trip-segment-data": {"updateTime": KEY_OFF}}}],
)
def test_an_events_state_without_a_trip_record_yields_nothing(attributes):
    assert parse_events_entity({"state": 0, "attributes": attributes}, DEVICE, METRIC) == []


def test_an_unreadable_entry_is_skipped_for_the_one_before_it():
    state = _events()
    entries = state["attributes"]["customEvents"]["xev-key-off-trip-segment-data"]["oemData"]["trip_data"]["stringArrayValue"]
    entries.append("{not json")

    (trip,) = parse_events_entity(state, DEVICE, METRIC)

    assert trip.values["distance"] == 11.0


# --- energytransferlogentry: Ford's charge log ----------------------------------


def test_charge_log_columns():
    (session,) = parse_energy_transfer(_charge_log(), DEVICE, METRIC)

    assert isinstance(session, SessionObservation)
    assert session.values == {
        "energy_kwh": 60.19749,
        "charge_type": "AC",
        "session_start_utc": datetime(2025, 11, 27, 16, 5, 9, tzinfo=UTC),
        "session_end_utc": datetime(2025, 11, 28, 4, 33, 5, tzinfo=UTC),
        "charge_duration_seconds": 21138,
        "plugged_in_duration_seconds": 57206,
        "distance_added": 367.5,
        "start_soc": 28,
        "end_soc": 100,
        "max_power": pytest.approx(10.4052),
        "min_power": pytest.approx(0.6012),
        "charging_kw": pytest.approx(6.781453876504839),
        "latitude": 0.0,
        "longitude": 0.0,
        "address": "123 Example St, Anytown, XX",
        "original_timestamp": datetime(2025, 11, 28, 7, 58, 23, tzinfo=UTC),
    }
    assert (session.location_name, session.network_name) == ("Example Charger", None)


def test_session_is_stamped_with_the_end_of_the_charge():
    (session,) = parse_energy_transfer(_charge_log(), DEVICE, METRIC)

    assert session.recorded_at == datetime(2025, 11, 28, 4, 33, 5, tzinfo=UTC)


def test_distance_added_is_the_one_value_read_in_the_home_assistant_unit():
    state = _charge_log()
    state["attributes"]["plugDetails"]["totalDistanceAdded"] = 64

    (session,) = parse_energy_transfer(state, DEVICE, IMPERIAL)

    assert session.values["distance_added"] == pytest.approx(103, abs=0.01)
    assert session.values["energy_kwh"] == 60.19749


def test_distance_added_without_a_unit_system_is_dropped():
    (session,) = parse_energy_transfer(_charge_log(), DEVICE, IngestContext("ha_fordpass"))

    assert "distance_added" not in session.values


def test_every_charge_log_attribute_is_read_or_named_as_ignored():
    """A new attribute from ha-fordpass fails here instead of vanishing."""
    assert _paths(_charge_log()["attributes"]) == CHARGE_LOG_READ | CHARGE_LOG_IGNORED


def test_an_unavailable_log_writes_no_session():
    assert parse_energy_transfer(_charge_log("charge_log_unavailable"), DEVICE, METRIC) == []


def test_a_log_with_neither_a_start_nor_energy_writes_no_session():
    state = {"state": "unknown", "attributes": {"friendly_name": "x", "chargerType": "AC_BASIC"}}

    assert parse_energy_transfer(state, DEVICE, METRIC) == []


def test_a_numeric_state_is_the_energy_when_the_attribute_is_missing():
    state = _charge_log()
    del state["attributes"]["energyConsumed"]

    (session,) = parse_energy_transfer(state, DEVICE, METRIC)

    assert session.values["energy_kwh"] == 60.197


def test_the_plug_in_time_stands_in_for_a_missing_charge_start():
    state = _charge_log()
    del state["attributes"]["energyTransferDuration"]

    (session,) = parse_energy_transfer(state, DEVICE, METRIC)

    assert session.values["session_start_utc"] == datetime(2025, 11, 27, 16, 3, 54, tzinfo=UTC)
    assert session.values["session_end_utc"] == datetime(2025, 11, 28, 7, 57, 20, tzinfo=UTC)


def test_the_city_names_a_place_that_has_no_name():
    state = _charge_log()
    state["attributes"]["location"]["name"] = None
    state["attributes"]["location"]["network"] = "ExampleNet"

    (session,) = parse_energy_transfer(state, DEVICE, METRIC)

    assert (session.location_name, session.network_name) == ("Anytown", "ExampleNet")


# --- metrics: Ford's raw metrics dict --------------------------------------------


def _metrics() -> dict:
    states = json.loads((FIXTURES / "ha_metrics" / "metrics_full.json").read_text())
    return states["sensor.fordpass_YOUR_VIN_metrics"]


def test_metrics_state_yields_status_rows_the_trip_figures_and_a_position():
    state = _metrics()
    state["attributes"]["position"]["value"]["gpsCoordinateMethod"] = "ACTUAL"

    parsed = parse_metrics_entity(state, DEVICE, METRIC)

    tables = sorted(o.table for o in parsed if isinstance(o, Observation))
    assert tables == ["ev_battery_status", "ev_trip_metrics", "ev_vehicle_status"]
    assert len([o for o in parsed if isinstance(o, PositionObservation)]) == 1


def test_a_dead_reckoned_position_is_left_out():
    parsed = parse_metrics_entity(_metrics(), DEVICE, METRIC)

    assert not [o for o in parsed if isinstance(o, PositionObservation)]


# --- etl: Ford's log of recent charges -------------------------------------------


def _history(*starts: str) -> dict:
    """An etl state with one entry per start, in the order given."""
    entry = _charge_log()["attributes"]
    entries = [
        {**entry, "id": f"entry-{n}", "energyTransferDuration": {"begin": start, "totalTime": 60}}
        for n, start in enumerate(starts)
    ]
    return {"state": len(entries), "attributes": {"etl": entries, "friendly_name": "etl"}}


def test_the_history_is_one_session_per_entry_oldest_first():
    sessions = parse_charge_history(
        _history("2025-11-29T10:00:00Z", "2025-11-27T16:05:09Z"), DEVICE, METRIC
    )

    assert [s.values["session_start_utc"].day for s in sessions] == [27, 29]
    assert all(s.is_source_record and s.raw == {} for s in sessions)
    assert [s.values["energy_transfer_log_id"] for s in sessions] == ["entry-1", "entry-0"]
    assert sessions[0].values["energy_kwh"] == 60.19749


def test_history_distance_is_km_and_left_out_when_home_assistant_is_imperial():
    """ha-fordpass rewrites the newest entry's distance in miles there."""
    state = _history("2025-11-27T16:05:09Z")

    (metric,) = parse_charge_history(state, DEVICE, METRIC)
    (imperial,) = parse_charge_history(state, DEVICE, IMPERIAL)

    assert metric.values["distance_added"] == 367.5
    assert "distance_added" not in imperial.values
    assert imperial.values["energy_kwh"] == metric.values["energy_kwh"]


@pytest.mark.parametrize("attributes", [{}, {"etl": None}, {"etl": "x"}, {"etl": [None, {}]}])
def test_a_history_with_nothing_readable_is_no_session(attributes):
    assert parse_charge_history({"state": 0, "attributes": attributes}, DEVICE, METRIC) == []


def test_four_entities_are_read():
    assert sorted(PARSERS) == ["energytransferlogentry", "etl", "events", "metrics"]
