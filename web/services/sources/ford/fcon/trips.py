"""FordConnect trips: folded from the raw archive when the ignition-off sample arrives."""

from __future__ import annotations

from functools import partial

from sqlalchemy.ext.asyncio import AsyncSession

from db.models.trip_metrics import EVTripMetrics
from web.services.sources.ford import trips
from web.services.sources.ford.fcon.history import telemetry_since_boundary
from web.services.sources.ford.fcon.identity import SOURCE_SYSTEM
from web.services.sources.ford.metrics import parse_time


async def record_trip_if_ended(
    db: AsyncSession, device_id: str, payload: dict
) -> EVTripMetrics | None:
    """If this telemetry sample switches the vehicle off after a drive, write the trip."""
    history = partial(telemetry_since_boundary, db, device_id, include_boundary=True)
    return await trips.record_trip_if_ended(
        db, device_id, payload, SOURCE_SYSTEM, history, parse_time(payload.get("updateTime"))
    )
