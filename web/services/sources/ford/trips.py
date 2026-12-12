"""Trips folded from Ford `metrics` samples when the ignition-off sample arrives.

Nothing is held in memory: the samples of the drive are read back from the
source's own raw archive, so a restart mid-drive loses nothing.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from db.models.trip_metrics import EVTripMetrics
from web.queries.trips import detect_trip_location_ids
from web.services.pipeline.derive import derive_trip
from web.services.pipeline.observation import TripObservation
from web.services.pipeline.trips import derived_trip_id, upsert_trip
from web.services.sources.ford.samples import trip_sample

# (until, is_boundary) -> the source's stored payloads since the previous
# ignition-off, that one included, oldest first.
History = Callable[[datetime, Callable[[dict], bool]], Awaitable[list[dict]]]


def is_ignition_off(payload: dict) -> bool:
    sample = trip_sample(payload)
    return sample is not None and not sample.ignition_on


async def record_trip_if_ended(
    db: AsyncSession,
    device_id: str,
    payload: dict,
    source_system: str,
    history: History,
    until: datetime | None = None,
) -> EVTripMetrics | None:
    """If this sample switches the vehicle off after a drive, write the trip.

    `payload` is `{"metrics": ..., "updateTime": ...}`; `until` is when the
    archive stored it, where that is not the payload's own time.
    """
    current = trip_sample(payload)
    if current is None or current.ignition_on:
        return None
    payloads = await history(until or current.at, is_ignition_off)
    samples = [s for p in payloads if (s := trip_sample(p)) is not None]
    if not samples or samples[-1] != current:
        # This sample never reached the archive, so the walk began at the one
        # before it. If that one is switched off too, what it collected is
        # the drive already stored, not a new one.
        if samples and not samples[-1].ignition_on:
            return None
        samples.append(current)
    fields = derive_trip(samples)
    if fields is None:
        return None
    start_loc, end_loc = await detect_trip_location_ids(
        db, device_id, fields["start_time"], fields["end_time"]
    )
    fields.update(start_location_id=start_loc, end_location_id=end_loc)
    trip_id = derived_trip_id(source_system, device_id, fields["start_time"])
    return await upsert_trip(db, TripObservation(device_id, trip_id, fields, source_system))
