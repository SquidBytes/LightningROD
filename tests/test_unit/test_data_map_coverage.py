"""Every unit-ful column the adapter writes has a mapping, and every mapping names a real field.

Columns are discovered from SQLAlchemy metadata, so a new one is checked
without editing a list. Field names are checked against the recorded payload
fixtures, the only ha-fordpass ground truth available at test time.
"""

import json
from pathlib import Path

import pytest

import db.models.battery_status  # noqa: F401
import db.models.charging_session  # noqa: F401
import db.models.trip_metrics  # noqa: F401
import db.models.vehicle_status  # noqa: F401
from db.models import Base
from web.services.sources.ford.ha_fordpass.adapter import DATA_MAP

pytestmark = pytest.mark.unit

# The tables the ha_fordpass adapter writes measurements to.
_WATCHED_TABLES: set[str] = {
    "ev_trip_metrics",
    "ev_charging_session",
    "ev_battery_status",
    "ev_vehicle_status",
}

# A column whose name contains one of these holds a physical quantity.
_UNIT_FUL_TOKENS: tuple[str, ...] = (
    "range", "distance", "energy_consumed", "temp", "efficiency", "capacity",
)

# Computed by the writers from columns that are themselves mapped: column -> its inputs.
_DERIVED: dict[tuple[str, str], tuple[tuple[str, str], ...]] = {
    # distance / energy_consumed.
    ("ev_trip_metrics", "efficiency"): (
        ("ev_trip_metrics", "distance"), ("ev_trip_metrics", "energy_consumed"),
    ),
    # The charge log carries no temperature; the status row nearest each end does.
    ("ev_charging_session", "battery_temp_start"): (("ev_battery_status", "hv_battery_temperature"),),
    ("ev_charging_session", "battery_temp_end"): (("ev_battery_status", "hv_battery_temperature"),),
    ("ev_charging_session", "ambient_temp_start"): (("ev_vehicle_status", "outside_temperature"),),
    ("ev_charging_session", "ambient_temp_end"): (("ev_vehicle_status", "outside_temperature"),),
}

# Written by no ingestion source.
_UNWRITTEN: set[tuple[str, str]] = {
    # Ford's metrics carry no cabin temperature; only the trip record does.
    ("ev_vehicle_status", "cabin_temperature"),
}

_FIXTURES_DIR = Path(__file__).parent.parent / "fixtures" / "ha_payloads"
_FIXTURE_VIN = "YOUR_VIN"
_METRICS_ID = f"sensor.fordpass_{_FIXTURE_VIN}_metrics"
_EVENTS_ID = f"sensor.fordpass_{_FIXTURE_VIN}_events"
_CHARGE_LOG_ID = f"sensor.fordpass_{_FIXTURE_VIN}_energytransferlogentry"
_TRIP_SEGMENT_PREFIX = "xev-key-off-trip-segment-data."
# The full Ford metrics dict; the four unit-matrix fixtures carry only a slice of it.
_FULL_METRICS = _FIXTURES_DIR.parent / "ha_metrics" / "metrics_full.json"


def _load_fixtures() -> list[tuple[str, dict]]:
    """Each fixture as {entity_id: state}; the charge-log captures are one bare state."""
    out = []
    for path in [*sorted(_FIXTURES_DIR.glob("*.json")), _FULL_METRICS]:
        payload = json.loads(path.read_text())
        out.append((path.name, {payload["entity_id"]: payload} if "entity_id" in payload else payload))
    return out


def _matrix_fixture() -> dict:
    return dict(_load_fixtures())["metric_ha_metric_vehicle.json"]


def _trip_segment_keys(attributes: dict) -> set[str]:
    """Keys of the JSON-encoded trip payload nested in customEvents."""
    xev = (attributes.get("customEvents") or {}).get("xev-key-off-trip-segment-data") or {}
    raw_array = ((xev.get("oemData") or {}).get("trip_data") or {}).get("stringArrayValue") or []
    keys: set[str] = set()
    for raw in raw_array:
        parsed = json.loads(raw) if isinstance(raw, str) else raw
        if isinstance(parsed, dict):
            keys |= set(parsed)
    return keys


def _resolves(entity_id: str, state: dict, field: str) -> bool:
    """Is `field` observable on this recorded entity payload?"""
    attributes = state.get("attributes") or {}
    if field.startswith(_TRIP_SEGMENT_PREFIX):
        return field.removeprefix(_TRIP_SEGMENT_PREFIX) in _trip_segment_keys(attributes)
    if entity_id != _METRICS_ID:
        node = attributes
        for segment in field.split("."):
            if not isinstance(node, dict) or segment not in node:
                return False
            node = node[segment]
        return True
    value = attributes.get(field)
    if value is None:
        # Coaching scores sit under customMetrics, keyed by a vehicle-specific
        # name that contains the mapped one.
        custom = attributes.get("customMetrics") or {}
        value = next((v for k, v in custom.items() if field in k), None)
    # Every metric is a {"value": ...} wrapper, or a list of them per wheel or door.
    wrappers = value if isinstance(value, list) else [value]
    return bool(wrappers) and all(isinstance(w, dict) and "value" in w for w in wrappers)


def _unit_ful_columns() -> set[tuple[str, str]]:
    return {
        (name, col.name)
        for name, table in Base.metadata.tables.items()
        if name in _WATCHED_TABLES
        for col in table.columns
        if any(token in col.name.lower() for token in _UNIT_FUL_TOKENS)
    }


def _mapped_columns() -> set[tuple[str, str]]:
    return {(m.db_table, m.db_column) for m in DATA_MAP.values()}


def test_watched_tables_are_present_in_metadata():
    """A missing table would make the coverage check pass on nothing."""
    assert _WATCHED_TABLES <= set(Base.metadata.tables)


def test_discovery_finds_the_known_unit_ful_columns():
    """A dropped token would let the coverage check pass on less."""
    assert _unit_ful_columns() >= {
        ("ev_trip_metrics", "distance"),
        ("ev_trip_metrics", "energy_consumed"),
        ("ev_trip_metrics", "efficiency"),
        ("ev_trip_metrics", "range_regenerated"),
        ("ev_trip_metrics", "ambient_temp"),
        ("ev_trip_metrics", "cabin_temp"),
        ("ev_trip_metrics", "outside_air_temp"),
        ("ev_charging_session", "distance_added"),
        ("ev_charging_session", "battery_temp_start"),
        ("ev_charging_session", "ambient_temp_end"),
        ("ev_battery_status", "hv_battery_range"),
        ("ev_battery_status", "hv_battery_max_range"),
        ("ev_battery_status", "hv_battery_capacity"),
        ("ev_battery_status", "hv_battery_temperature"),
        ("ev_vehicle_status", "outside_temperature"),
    }


def test_every_unit_ful_column_is_mapped_derived_or_unwritten():
    unaccounted = _unit_ful_columns() - _mapped_columns() - set(_DERIVED) - _UNWRITTEN

    assert not unaccounted, f"unit-ful columns with no DATA_MAP entry: {sorted(unaccounted)}"


def test_every_derived_column_is_computed_from_mapped_columns():
    for column, inputs in _DERIVED.items():
        assert set(inputs) <= _mapped_columns(), column


def test_no_exemption_names_a_mapped_or_unknown_column():
    """An exemption that outlives its reason hides the next gap."""
    exempt = set(_DERIVED) | _UNWRITTEN

    assert exempt <= _unit_ful_columns()
    assert not exempt & _mapped_columns()


def test_every_mapping_field_appears_in_a_recorded_payload():
    """A `cabinTemperature` attribute and an `xevBatteryAmperage` metric that never existed
    once stayed mapped through a green suite."""
    fixtures = _load_fixtures()
    unresolved = sorted(
        f"{pattern}.{mapping.source_field}"
        for (pattern, _), mapping in DATA_MAP.items()
        if not any(
            (entity_id := pattern.replace("{vin}", _FIXTURE_VIN)) in payload
            and _resolves(entity_id, payload[entity_id], mapping.source_field)
            for _, payload in fixtures
        )
    )

    assert not unresolved, f"mapped fields no recorded payload carries: {unresolved}"


def test_the_map_reads_only_the_three_parsed_entities():
    patterns = {pattern.replace("{vin}", _FIXTURE_VIN) for pattern, _ in DATA_MAP}

    assert patterns == {_METRICS_ID, _EVENTS_ID, _CHARGE_LOG_ID}


def test_the_resolver_rejects_fields_that_are_absent():
    """The resolver must not wave through anything it is handed."""
    payload = _matrix_fixture()

    assert _resolves(_METRICS_ID, payload[_METRICS_ID], "xevBatteryRange")
    assert not _resolves(_METRICS_ID, payload[_METRICS_ID], "xevBatteryAmperage")
    assert _resolves(_EVENTS_ID, payload[_EVENTS_ID], f"{_TRIP_SEGMENT_PREFIX}trip_duration")
    assert not _resolves(_EVENTS_ID, payload[_EVENTS_ID], f"{_TRIP_SEGMENT_PREFIX}not_a_key")
    assert _resolves(_CHARGE_LOG_ID, payload[_CHARGE_LOG_ID], "plugDetails.totalDistanceAdded")
    assert not _resolves(_CHARGE_LOG_ID, payload[_CHARGE_LOG_ID], "plugDetails.batteryTemperature")
    assert not _resolves(_CHARGE_LOG_ID, payload[_CHARGE_LOG_ID], "batteryTemperature")


def test_an_unwrapped_metric_does_not_count_as_present():
    flat = {"state": 1, "attributes": {"xevBatteryRange": 343.9}}

    assert not _resolves(_METRICS_ID, flat, "xevBatteryRange")
