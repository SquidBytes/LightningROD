"""One charging-session row per charge, whichever sources record it.

HA's energy-transfer log entry is Ford's own record of the whole charge, so
it wins everything it measures. FordConnect adds what only per-minute
telemetry sees. Columns a user curates, or that come from an approved
location, are fill-only: a merge never overwrites them. Manual and imported
sessions are never changed, nor is a field the user set on any session.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from db.models.battery_status import EVBatteryStatus
from db.models.charging_session import EVChargingSession
from db.models.vehicle_status import EVVehicleStatus
from web.queries.locations import get_location_defaults, resolve_location
from web.queries.sessions import find_matching_sessions
from web.queries.settings import resolve_network
from web.queries.trips import nearest_gps
from web.services.pipeline.edited import unedited
from web.services.pipeline.observation import INGEST_SCHEMA_VERSION, SessionObservation
from web.services.pipeline.status import nearest_reading
from web.services.source_merge import (
    Rule,
    is_km_mile_twin,
    merge_values,
)
from web.services.source_system import INGESTED, SourceSystem
from web.util.timestamps import utc

logger = logging.getLogger("lightningrod.pipeline.sessions")


def checked_distance_added(current: dict, incoming: dict, incoming_source: str) -> Any:
    """HA's range added, unless it is FordConnect's converted between km and miles.

    HA localizes totalDistanceAdded, the class of bug that double-converted
    trip distances. Range added and a range-estimate change measure slightly
    different things, so only the x1.609 signature overrules HA.
    """
    fcon_side, ha_side = (incoming, current) if incoming_source == SourceSystem.FCON else (current, incoming)
    ha_value, fcon_value = float(ha_side["distance_added"]), float(fcon_side["distance_added"])
    if not is_km_mile_twin(ha_value, fcon_value):
        return ha_side["distance_added"]
    logger.warning(
        "Charge distance_added looks unit-converted for %s starting %s: Home Assistant "
        "%.3f km, FordConnect range gain %.3f km; storing FordConnect's",
        current.get("device_id") or incoming.get("device_id"),
        current.get("session_start_utc") or incoming.get("session_start_utc"),
        ha_value,
        fcon_value,
    )
    return fcon_side["distance_added"]


# Winner name for columns neither source may overwrite once set.
KEEP = "keep"
_CURATED = "curated or from the approved location; fill-only"

SESSION_PRECEDENCE: dict[str, Rule] = {
    "energy_transfer_log_id": Rule(SourceSystem.HA_FORDPASS, "Ford's id for the log entry; only the log carries it"),
    "session_start_utc": Rule(SourceSystem.HA_FORDPASS, "Ford's log timestamps; FCON's are per-minute samples"),
    "session_end_utc": Rule(SourceSystem.HA_FORDPASS, "Ford's log timestamps; FCON's are per-minute samples"),
    "charge_duration_seconds": Rule(SourceSystem.HA_FORDPASS, "measured by the vehicle for the whole charge"),
    "plugged_in_duration_seconds": Rule(SourceSystem.HA_FORDPASS, "measured plug time; FCON starts at first charging sample"),
    "energy_kwh": Rule(SourceSystem.HA_FORDPASS, "energy the vehicle logged; FCON's is a pack-estimate delta"),
    "start_soc": Rule(SourceSystem.HA_FORDPASS, "log's first/last SoC"),
    "end_soc": Rule(SourceSystem.HA_FORDPASS, "log's first/last SoC"),
    "max_power": Rule(SourceSystem.HA_FORDPASS, "log covers every second; FCON samples once a minute"),
    "min_power": Rule(SourceSystem.HA_FORDPASS, "log covers every second; FCON samples once a minute"),
    "charging_kw": Rule(SourceSystem.HA_FORDPASS, "log's weighted average; FCON's is the last live sample"),
    "distance_added": Rule(
        SourceSystem.HA_FORDPASS, "log's range added, unless it is FCON's x1.609", resolve=checked_distance_added
    ),
    "charge_type": Rule(SourceSystem.HA_FORDPASS, "the log names the charger type directly"),
    "address": Rule(SourceSystem.HA_FORDPASS, "only the log carries a street address"),
    "latitude": Rule(SourceSystem.HA_FORDPASS, "the log's location is where Ford recorded the charge"),
    "longitude": Rule(SourceSystem.HA_FORDPASS, "the log's location is where Ford recorded the charge"),
    "plug_status": Rule(SourceSystem.FCON, "live plug state at the unplug sample"),
    "charging_status": Rule(SourceSystem.FCON, "live charge display state"),
    "station_status": Rule(SourceSystem.FCON, "only telemetry reports the station link"),
    "charging_voltage": Rule(SourceSystem.FCON, "only telemetry reports charger volts"),
    "charging_amperage": Rule(SourceSystem.FCON, "only telemetry reports charger amps"),
    "estimated_end_utc": Rule(SourceSystem.FCON, "only telemetry reports time-to-full"),
    "battery_temp_start": Rule(SourceSystem.FCON, "read at the start; the log carries no temperature"),
    "battery_temp_end": Rule(SourceSystem.FCON, "read at the end; the log carries no temperature"),
    "ambient_temp_start": Rule(SourceSystem.FCON, "read at the start; the log carries no temperature"),
    "ambient_temp_end": Rule(SourceSystem.FCON, "read at the end; the log carries no temperature"),
    "location_id": Rule(KEEP, _CURATED),
    "location_name": Rule(KEEP, _CURATED),
    "location_type": Rule(KEEP, _CURATED),
    "network_id": Rule(KEEP, _CURATED),
    "stall_id": Rule(KEEP, _CURATED),
    "evse_voltage": Rule(KEEP, _CURATED),
    "evse_amperage": Rule(KEEP, _CURATED),
    "evse_kw": Rule(KEEP, _CURATED),
    "evse_energy_kwh": Rule(KEEP, _CURATED),
    "evse_max_power_kw": Rule(KEEP, _CURATED),
    "charger_rated_kw": Rule(KEEP, _CURATED),
    "evse_source": Rule(KEEP, _CURATED),
    "is_free": Rule(KEEP, _CURATED),
    "cost": Rule(KEEP, _CURATED),
    "cost_without_overrides": Rule(KEEP, _CURATED),
    "cost_source": Rule(KEEP, _CURATED),
    "estimated_cost": Rule(KEEP, _CURATED),
    "source_system": Rule(SourceSystem.HA_FORDPASS, "one label whichever source arrived first"),
}


def is_mergeable(row: EVChargingSession) -> bool:
    return row.source_system in INGESTED


def session_values(row: EVChargingSession) -> dict[str, Any]:
    return {f: getattr(row, f) for f in (*SESSION_PRECEDENCE, "device_id")}


def apply_session_merge(
    row: EVChargingSession, incoming: dict, incoming_source: str
) -> dict[str, Any]:
    """Merge `incoming` into `row` in place; returns what changed."""
    changes = merge_values(
        SESSION_PRECEDENCE, session_values(row), unedited(row, incoming), incoming_source
    )
    for field, value in changes.items():
        setattr(row, field, value)
    return changes


def refresh_own_row(row: EVChargingSession, derived: dict, *, fill_only: bool = False) -> None:
    """The same source reporting its own charge again.

    An estimate is folded afresh, so its measured columns refresh and curated
    ones only fill. A source's own record never changes once written, so
    with `fill_only` it only fills gaps and the user's edits stand.
    """
    for field, value in unedited(row, derived).items():
        rule = SESSION_PRECEDENCE.get(field)
        keep = fill_only or (rule is not None and rule.winner == KEEP)
        if keep and getattr(row, field) is not None:
            continue
        setattr(row, field, value)


async def _measured_position(
    db: AsyncSession, obs: SessionObservation
) -> tuple[float | None, float | None]:
    """The session's coordinates; 0,0 is a broken reading, so use the nearest stored fix."""
    lat, lon = obs.values.get("latitude"), obs.values.get("longitude")
    if lat is None or lon is None:
        return None, None
    if (float(lat), float(lon)) != (0.0, 0.0):
        return lat, lon
    return await nearest_gps(db, obs.device_id, obs.values["session_start_utc"]) or (None, None)


# Session column -> (the status column that measures it, which end of the charge).
_TEMPERATURES = {
    "battery_temp_start": (EVBatteryStatus.hv_battery_temperature, "session_start_utc"),
    "battery_temp_end": (EVBatteryStatus.hv_battery_temperature, "session_end_utc"),
    "ambient_temp_start": (EVVehicleStatus.outside_temperature, "session_start_utc"),
    "ambient_temp_end": (EVVehicleStatus.outside_temperature, "session_end_utc"),
}


async def _temperatures(
    db: AsyncSession, obs: SessionObservation, row: EVChargingSession | None
) -> dict[str, float]:
    """Temperatures the source did not measure, from the status rows nearest each end."""
    found: dict[str, float] = {}
    for column, (reading, end) in _TEMPERATURES.items():
        at = obs.values.get(end)
        known = obs.values.get(column) is not None or getattr(row, column, None) is not None
        if known or at is None:
            continue
        if (value := await nearest_reading(db, reading, obs.device_id, at)) is not None:
            found[column] = value
    return found


async def _location_fields(
    db: AsyncSession, obs: SessionObservation, lat: float | None, lon: float | None
) -> dict[str, Any]:
    """Place columns from the resolved location; the source's own name is only a fallback."""
    network_id = await resolve_network(
        db, network_name=obs.network_name, source_system=obs.source_system
    )
    location_id = await resolve_location(
        db,
        latitude=lat,
        longitude=lon,
        address=obs.values.get("address"),
        network_id=network_id,
        network_name=obs.network_name,
        location_name=obs.location_name,
        source_system=obs.source_system,
    )
    defaults = await get_location_defaults(db, location_id)
    return {
        "location_id": location_id,
        "location_name": defaults.location_name or obs.location_name,
        "location_type": defaults.location_type,
        "network_id": defaults.network_id or network_id,
        "charge_type": obs.values.get("charge_type") or defaults.charge_type,
        "stall_id": defaults.stall_id,
        "evse_voltage": defaults.evse_voltage,
        "evse_amperage": defaults.evse_amperage,
        "charger_rated_kw": defaults.charger_rated_kw,
        "evse_source": "stall_default" if defaults.stall_id else None,
    }


async def _overlapping(
    db: AsyncSession, obs: SessionObservation, *wanted: ColumnElement[bool]
) -> EVChargingSession | None:
    """The wanted session that shares the most time with `obs`, or None.

    Energy is not compared: Ford's log counts it at the charger and an
    estimate counts it in the pack, so one charge differs by the losses.
    """
    start = utc(obs.values["session_start_utc"])
    end = utc(obs.values.get("session_end_utc") or start)
    row_end = func.coalesce(EVChargingSession.session_end_utc, EVChargingSession.session_start_utc)
    rows = await db.scalars(
        select(EVChargingSession).where(
            EVChargingSession.device_id == obs.device_id,
            EVChargingSession.session_start_utc <= end,
            row_end >= start,
            *wanted,
        )
    )

    def closeness(row: EVChargingSession) -> tuple[timedelta, timedelta]:
        row_start = utc(row.session_start_utc)
        shared = min(end, utc(row.session_end_utc or row_start)) - max(start, row_start)
        return shared, -abs(row_start - start)

    return max(rows.all(), key=closeness, default=None)


async def _settled(db: AsyncSession, obs: SessionObservation) -> bool:
    """Whether the user already chose their own session over this source record."""
    log_id = obs.values.get("energy_transfer_log_id")
    if log_id is None:
        return False
    return await db.scalar(
        select(EVChargingSession.id).where(
            EVChargingSession.device_id == obs.device_id,
            EVChargingSession.energy_transfer_log_id == log_id,
            EVChargingSession.source_system.not_in(INGESTED),
        ).limit(1)
    ) is not None


async def _same_charge(
    db: AsyncSession, obs: SessionObservation
) -> tuple[EVChargingSession | None, EVChargingSession | None, int | None]:
    """(this source's own row, another source's row to merge into, a protected row's id)."""
    source, start = obs.source_system, obs.values["session_start_utc"]
    # Ford's id names the charge outright, whatever times a row was stored with.
    if (log_id := obs.values.get("energy_transfer_log_id")) is not None:
        known = await db.scalar(
            select(EVChargingSession).where(
                EVChargingSession.device_id == obs.device_id,
                EVChargingSession.energy_transfer_log_id == log_id,
                EVChargingSession.source_system.in_(INGESTED),
            )
        )
        if known is not None:
            return (known, None, None) if known.source_system == source else (None, known, None)
    own = await db.scalar(
        select(EVChargingSession).where(
            EVChargingSession.device_id == obs.device_id,
            EVChargingSession.source_system == source,
            EVChargingSession.session_start_utc == start,
        )
    )
    if own is not None:
        return own, None, None
    # This source's estimate of the charge a record reports, or the record an estimate repeats.
    counterpart = await _overlapping(
        db,
        obs,
        EVChargingSession.source_system == source,
        EVChargingSession.is_source_record != obs.is_source_record,
    )
    if counterpart is not None:
        return counterpart, None, None
    matches = await find_matching_sessions(db, obs.device_id, start, obs.values.get("energy_kwh"))
    def first(wanted) -> int | None:
        return next((mid for mid, other in matches if wanted(other)), None)

    # Only a source's own record may be the same charge a few minutes off;
    # two estimates that close are two short charges.
    if obs.is_source_record and (own_id := first(lambda other: other == source)) is not None:
        return await db.get(EVChargingSession, own_id), None, None
    others = EVChargingSession.source_system.in_([s for s in INGESTED if s != source])
    if (overlap := await _overlapping(db, obs, others)) is not None:
        return None, overlap, None
    # Start and energy only decide when one side has no end to compare.
    if (other_id := first(lambda other: other in INGESTED and other != source)) is not None:
        near = await db.get(EVChargingSession, other_id)
        if near is not None and None in (near.session_end_utc, obs.values.get("session_end_utc")):
            return None, near, None
    return None, None, first(lambda other: other not in INGESTED)


async def upsert_session(db: AsyncSession, obs: SessionObservation) -> EVChargingSession | None:
    """Store one charge; returns its row, or None when it is not written.

    A manual or imported session is never changed. A charge that repeats one
    is dropped, unless it is the source's own record: that is stored beside
    it and flagged for the review queue.
    """
    source = obs.source_system
    if await _settled(db, obs):
        return None
    lat, lon = await _measured_position(db, obs)
    values = {**obs.values, "latitude": lat, "longitude": lon}
    own, other, protected_id = await _same_charge(db, obs)
    if protected_id is not None and not obs.is_source_record:
        logger.info("%s session matches protected session %s; not written", source, protected_id)
        return None
    target = own or other
    values.update(await _temperatures(db, obs, target))

    # Resolve a place only when the row does not already have one, so a merge
    # or re-parse never creates a stray unverified location.
    if target is None or target.location_id is None:
        values.update(await _location_fields(db, obs, lat, lon))

    if own is not None:
        if obs.is_source_record and not own.is_source_record:
            # The record replaces the estimate's measured columns, once.
            apply_session_merge(own, values, source)
            own.is_source_record = True
        else:
            refresh_own_row(own, values, fill_only=own.is_source_record)
        return own
    if other is not None:
        apply_session_merge(other, {**values, "source_system": source}, source)
        other.is_source_record = other.is_source_record or obs.is_source_record
        return other

    values.setdefault("original_timestamp", values["session_start_utc"])
    session = EVChargingSession(
        device_id=obs.device_id,
        source_system=source,
        is_complete=True,
        is_source_record=obs.is_source_record,
        recorded_at=obs.recorded_at,
        ingest_schema_version=INGEST_SCHEMA_VERSION.get(source),
        duplicate_of_id=protected_id,
        needs_review=protected_id is not None,
        review_type="duplicate" if protected_id is not None else None,
        **values,
    )
    db.add(session)
    await db.flush()
    logger.info(
        "Stored %s charging session: %s kWh, %s -> %s%%",
        source, values.get("energy_kwh"), values.get("start_soc"), values.get("end_soc"),
    )
    return session
