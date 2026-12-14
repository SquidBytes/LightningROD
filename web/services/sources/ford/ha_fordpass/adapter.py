"""ha-fordpass adapter: one Home Assistant state in, rows from the shared writers out.

`parser.py` turns a state into observations and never touches the database;
this module hands them to the pipeline. Trips and charge sessions are folded
from the `metrics` samples in `ha_raw_events` when the ignition-off or unplug
sample arrives, as FordConnect folds them from its own archive. Ford's charge
log then refines the session.
"""

from __future__ import annotations

import logging
import traceback
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from db.models.raw_event import HARawEvent
from web.services.pipeline.context import IngestContext
from web.services.pipeline.location import record_position
from web.services.pipeline.observation import (
    Observation,
    PositionObservation,
    SessionObservation,
    TripObservation,
)
from web.services.pipeline.sessions import upsert_session
from web.services.pipeline.status import upsert_status
from web.services.pipeline.trips import apply_trip_record, enrich_newest_trip
from web.services.sources.ford.ha_fordpass.entities import (
    FordpassEntity,
    parse_entity_id,
)
from web.services.sources.ford.ha_fordpass.parser import (
    DATA_MAP,
    PARSERS,
    TRIPS,
    Parsed,
    parse_events_entity,
)
from web.services.sources.ford.history import since_boundary
from web.services.sources.ford.metrics import parse_time
from web.services.sources.ford.sessions import session_if_ended
from web.services.sources.ford.trips import History, record_trip_if_ended
from web.services.vehicles.auto_create import ensure_vehicle
from web.util.device_ids import redact, short_device

__all__ = ["DATA_MAP", "ingest_event", "process_event"]

logger = logging.getLogger("lightningrod.sources.ha_fordpass")

# Home Assistant freezes last_changed while only attributes change; the
# archive is keyed on last_updated for the same reason.
_SENT_AT = ("last_updated", "last_changed")


def _ford_payload(new_state: dict) -> dict:
    """A metrics state in the shape FordConnect telemetry has."""
    sent = next((new_state[k] for k in _SENT_AT if new_state.get(k)), None)
    return {"metrics": new_state.get("attributes") or {}, "updateTime": sent}


def _metrics_history(
    db: AsyncSession, device_id: str, *, include_boundary: bool = True
) -> History:
    """Archived metrics states since the previous boundary state, as Ford payloads."""
    filters = (HARawEvent.device_id == device_id, HARawEvent.slug == "metrics")

    async def history(until: datetime, is_boundary) -> list[dict]:
        states = await since_boundary(
            db, HARawEvent, filters, until,
            lambda state: is_boundary(_ford_payload(state)), include_boundary=include_boundary,
        )
        return [_ford_payload(state) for state in states]

    return history


async def _archived_trip_record(
    db: AsyncSession, device_id: str, ctx: IngestContext
) -> list[Parsed]:
    """Ford's newest archived trip record: it may have arrived before the drive was folded."""
    state = await db.scalar(
        select(HARawEvent.payload)
        .where(HARawEvent.device_id == device_id, HARawEvent.slug == "events")
        .order_by(HARawEvent.recorded_at.desc())
        .limit(1)
    )
    return parse_events_entity(state, device_id, ctx) if isinstance(state, dict) else []


async def _record_session_if_ended(
    db: AsyncSession, device_id: str, payload: dict, ctx: IngestContext
) -> None:
    """If this metrics state is an unplug that closes a charge, write the session."""
    ended = await session_if_ended(
        payload, _metrics_history(db, device_id, include_boundary=False),
        parse_time(payload["updateTime"]), archived_only=True,
    )
    if ended is not None:
        current, fields = ended
        await upsert_session(db, SessionObservation(device_id, current.at, fields, ctx.source_system))


async def _write(
    db: AsyncSession, entity: FordpassEntity, new_state: dict, parsed: list[Parsed],
    ctx: IngestContext, trips_only: bool,
) -> None:
    device_id = entity.device_id
    if not trips_only:
        await upsert_status(
            db, [o for o in parsed if isinstance(o, Observation) and o.table != TRIPS]
        )
        for obs in parsed:
            if isinstance(obs, PositionObservation):
                await record_position(db, obs)
            elif isinstance(obs, SessionObservation):
                await upsert_session(db, obs)
    if entity.slug == "metrics":
        payload = _ford_payload(new_state)
        if not trips_only:
            await _record_session_if_ended(db, device_id, payload, ctx)
        # Before the regen below, which only lands on a trip already stored.
        trip = await record_trip_if_ended(
            db, device_id, payload, ctx.source_system, _metrics_history(db, device_id),
            parse_time(payload["updateTime"]),
        )
        if trip is not None:
            parsed = [*parsed, *await _archived_trip_record(db, device_id, ctx)]
    for obs in parsed:
        if isinstance(obs, TripObservation):
            await apply_trip_record(db, obs)
        elif isinstance(obs, Observation) and obs.table == TRIPS:
            await enrich_newest_trip(db, obs)


async def ingest_event(
    entity_id: str, new_state: dict | None, ctx: IngestContext, db: AsyncSession,
    *, trips_only: bool = False,
) -> list[Parsed]:
    """Parse one state and write what it holds; returns the observations.

    Raises on failure, for callers that count failures themselves (replay).
    `trips_only` leaves the status, position and session tables alone.
    """
    entity = parse_entity_id(entity_id)
    parse = PARSERS.get(entity.slug) if entity else None
    if entity is None or parse is None or not isinstance(new_state, dict):
        return []
    parsed = parse(new_state, entity.device_id, ctx)
    if parsed:
        await ensure_vehicle(
            db, entity.device_id, source_system=ctx.source_system, vin=entity.device_id
        )
    await _write(db, entity, new_state, parsed, ctx, trips_only)
    return parsed


async def process_event(
    entity_id: str, new_state: dict | None, ctx: IngestContext, db: AsyncSession
) -> list[Parsed] | None:
    """`ingest_event` for the socket loop: never raises.

    A failure is logged with the device's last four characters, its writes
    are undone, and None is returned; `db` stays usable for the next event.
    """
    try:
        async with db.begin_nested():
            return await ingest_event(entity_id, new_state, ctx, db)
    except Exception as exc:
        entity = parse_entity_id(entity_id)
        device_id = entity.device_id if entity else None
        logger.error(
            "ha_fordpass %s failed for %s:\n%s",
            entity.slug if entity else "?",
            short_device(device_id),
            redact("".join(traceback.format_exception(exc)).rstrip(), device_id),
        )
        return None
