"""Home Assistant fordpass entity states -> observations.

Pure: no database, no clock, no module state. Three entities are read, each
carrying a Ford payload that ha-fordpass passes through unchanged:

- `metrics`: Ford's raw metrics dict, the one FordConnect telemetry carries.
- `events`: Ford's trip record. Ford refreshes it for only some drives, so
  it adds detail to a trip and never makes one.
- `energytransferlogentry`: Ford's log of the last finished charge.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import timedelta
from typing import Any

from web.services.charge_types import normalize_charge_type
from web.services.pipeline.context import IngestContext
from web.services.pipeline.observation import (
    Observation,
    PositionObservation,
    SessionObservation,
    TripObservation,
)
from web.services.pipeline.trips import compute_trip_id
from web.services.sources.ford.metrics import (
    FIELDS,
    TRIP_FIELDS,
    data_map,
    parse_metrics,
    parse_time,
    parse_trip_enrichment,
)
from web.services.sources.ford.samples import position_observation
from web.services.units.data_map import DataMapping, SourceKind, SourceRef
from web.services.units.resolve import convert
from web.util.numbers import safe_float

Parsed = Observation | TripObservation | SessionObservation | PositionObservation
Parser = Callable[[dict, str, IngestContext], list[Parsed]]

METRICS = SourceRef("sensor.fordpass_{vin}_metrics", SourceKind.HA_ENTITY)
EVENTS = SourceRef("sensor.fordpass_{vin}_events", SourceKind.HA_ENTITY)
CHARGE_LOG = SourceRef("sensor.fordpass_{vin}_energytransferlogentry", SourceKind.HA_ENTITY)

TRIP_RECORD = "xev-key-off-trip-segment-data"
TRIPS = "ev_trip_metrics"
SESSIONS = "ev_charging_session"
_METRIC_UNIT = {"Wh": "kWh", "W": "kW"}


def _row(
    source: SourceRef, field: str, unit: str, table: str, column: str,
    notes: str | None = None, *, localized: bool = False,
) -> DataMapping:
    return DataMapping(
        source, field, unit, table, column, _METRIC_UNIT.get(unit, unit), notes,
        ha_unit_system_converted=localized,
    )


TRIP_RECORD_MAP: tuple[DataMapping, ...] = tuple(
    _row(EVENTS, f"{TRIP_RECORD}.{key}", unit, TRIPS, column)
    for key, unit, column in (
        ("distance_traveled", "km", "distance"),
        ("energy_consumed", "Wh", "energy_consumed"),
        ("trip_duration", "s", "duration"),
        ("ambient_temperature", "degC", "ambient_temp"),
        ("cabin_temperature", "degC", "cabin_temp"),
        ("outside_air_ambient_temperature", "degC", "outside_air_temp"),
    )
)

CHARGE_LOG_MAP: tuple[DataMapping, ...] = (
    _row(CHARGE_LOG, "energyConsumed", "kWh", SESSIONS, "energy_kwh"),
    _row(CHARGE_LOG, "energyTransferDuration.totalTime", "s", SESSIONS, "charge_duration_seconds"),
    _row(CHARGE_LOG, "plugDetails.totalPluggedInTime", "s", SESSIONS, "plugged_in_duration_seconds"),
    _row(
        CHARGE_LOG, "plugDetails.totalDistanceAdded", "km", SESSIONS, "distance_added",
        "The one value ha-fordpass converts to the Home Assistant unit system", localized=True,
    ),
    _row(CHARGE_LOG, "stateOfCharge.firstSOC", "%", SESSIONS, "start_soc"),
    _row(CHARGE_LOG, "stateOfCharge.lastSOC", "%", SESSIONS, "end_soc"),
    _row(CHARGE_LOG, "power.max", "W", SESSIONS, "max_power"),
    _row(CHARGE_LOG, "power.min", "W", SESSIONS, "min_power"),
    _row(CHARGE_LOG, "power.weightedAverage", "W", SESSIONS, "charging_kw"),
)

DATA_MAP: dict[tuple[str, str], DataMapping] = {
    **data_map(METRICS, FIELDS + TRIP_FIELDS),
    **{(m.source.pattern, m.source_field): m for m in (*TRIP_RECORD_MAP, *CHARGE_LOG_MAP)},
}

# Every attribute path the charge log carries is in one of these two sets.
CHARGE_LOG_READ = frozenset(m.source_field for m in CHARGE_LOG_MAP) | {
    "chargerType", "timeStamp",
    "energyTransferDuration.begin", "energyTransferDuration.end",
    "plugDetails.plugInTime", "plugDetails.plugOutTime",
    "location.name", "location.network", "location.latitude", "location.longitude",
    "location.address.address1", "location.address.city", "location.address.state",
}
CHARGE_LOG_IGNORED = frozenset({
    "eventType", "preferredChargeAmount", "targetSoc",
    "plugDetails.plugInDte", "power.median", "power.average", "stateOfCharge.socDifference",
    "location.id", "location.type", "location.geoHash", "location.tags",
    "location.timeZoneOffset", "location.address.address2", "location.address.country",
    "location.address.postalCode",
    # Added by Home Assistant itself.
    "icon", "friendly_name",
})


def _dig(data: Any, path: str) -> Any:
    for key in path.split("."):
        data = data.get(key) if isinstance(data, dict) else None
    return data


def _numbers(
    mappings: tuple[DataMapping, ...], data: dict, ctx: IngestContext, prefix: str = ""
) -> tuple[dict[str, Any], dict[str, Any]]:
    """(column -> metric value, source field -> raw value) for the mapped fields present."""
    values: dict[str, Any] = {}
    raw: dict[str, Any] = {}
    for mapping in mappings:
        value = _dig(data, mapping.source_field.removeprefix(prefix))
        if value is None or isinstance(value, bool):
            continue
        raw[mapping.source_field] = value
        if (number := convert(mapping, value, ctx)) is not None:
            values[mapping.db_column] = number
    return values, raw


def parse_metrics_entity(new_state: dict, device_id: str, ctx: IngestContext) -> list[Parsed]:
    """Status rows, the newest trip's regen and scores, and a measured position."""
    attrs = new_state.get("attributes") or {}
    rows = parse_metrics(attrs)
    if (trip := parse_trip_enrichment(attrs)) is not None:
        rows.append(trip)
    parsed: list[Parsed] = [
        Observation(device_id, r.table, r.recorded_at, r.values, ctx.source_system, r.raw)
        for r in rows
    ]
    if (position := position_observation(device_id, attrs, ctx.source_system)) is not None:
        parsed.append(position)
    return parsed


def _newest_trip(record: dict) -> dict | None:
    """The last readable entry of the record's JSON-string list."""
    entries = _dig(record, "oemData.trip_data.stringArrayValue")
    for entry in reversed(entries if isinstance(entries, list) else []):
        try:
            trip = json.loads(entry) if isinstance(entry, str) else entry
        except json.JSONDecodeError:
            continue
        if isinstance(trip, dict):
            return trip
    return None


def parse_events_entity(new_state: dict, device_id: str, ctx: IngestContext) -> list[Parsed]:
    """Ford's trip record: km, Wh, seconds and degrees C, whatever Home Assistant is set to."""
    record = _dig(new_state.get("attributes"), f"customEvents.{TRIP_RECORD}")
    if not isinstance(record, dict):
        return []
    # Home Assistant freezes last_changed while only attributes change, so the
    # drive ends at the record's own time or it is not a trip at all.
    update_time = record.get("updateTime")
    end, trip = parse_time(update_time), _newest_trip(record)
    trip_id = compute_trip_id(device_id, update_time)
    if end is None or trip is None or trip_id is None:
        return []
    values, raw = _numbers(TRIP_RECORD_MAP, trip, ctx, f"{TRIP_RECORD}.")
    values["end_time"] = end
    if duration := values.get("duration"):
        values["start_time"] = end - timedelta(seconds=duration)
    return [TripObservation(device_id, trip_id, values, ctx.source_system, raw)]


def _address(parts: Any) -> str | None:
    parts = parts if isinstance(parts, dict) else {}
    return ", ".join(p for k in ("address1", "city", "state") if (p := parts.get(k))) or None


def parse_energy_transfer(new_state: dict, device_id: str, ctx: IngestContext) -> list[Parsed]:
    """Ford's log entry for the last finished charge.

    The state is the energy in kWh, or `unavailable`. Paths not read are
    listed in `CHARGE_LOG_IGNORED`. Battery and outside temperatures are not
    on this entity; the session writer takes them from the status rows.
    """
    attrs = new_state.get("attributes") or {}
    values, raw = _numbers(CHARGE_LOG_MAP, attrs, ctx)
    if "energy_kwh" not in values and (energy := safe_float(new_state.get("state"))) is not None:
        values["energy_kwh"] = energy
    start = parse_time(_dig(attrs, "energyTransferDuration.begin")) or parse_time(
        _dig(attrs, "plugDetails.plugInTime")
    )
    end = parse_time(_dig(attrs, "energyTransferDuration.end")) or parse_time(
        _dig(attrs, "plugDetails.plugOutTime")
    )
    # Home Assistant always sends friendly_name and icon, so an entity with no
    # log entry still has attributes. A session is keyed by its start.
    if start is None:
        return []
    location = attrs.get("location")
    place: dict = location if isinstance(location, dict) else {}
    network = place.get("network")
    optional = {
        "charge_type": normalize_charge_type(attrs.get("chargerType")),
        "session_end_utc": end,
        "latitude": safe_float(place.get("latitude")),
        "longitude": safe_float(place.get("longitude")),
        "address": _address(place.get("address")),
        "original_timestamp": parse_time(attrs.get("timeStamp")),
    }
    values.update(session_start_utc=start, **{k: v for k, v in optional.items() if v is not None})
    return [
        SessionObservation(
            device_id, end or start, values, ctx.source_system,
            location_name=place.get("name") or _dig(place, "address.city"),
            network_name=network if network and str(network).upper() != "UNKNOWN" else None,
            is_source_record=True,
            raw=raw,
        )
    ]


PARSERS: dict[str, Parser] = {
    "metrics": parse_metrics_entity,
    "events": parse_events_entity,
    "energytransferlogentry": parse_energy_transfer,
}
