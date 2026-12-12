"""Recent FordConnect telemetry, read back from the raw archive."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from db.models.fcon_raw_sample import FconRawSample
from web.services.sources.ford.history import since_boundary


async def telemetry_since_boundary(
    db: AsyncSession,
    device_id: str,
    until: datetime,
    is_boundary: Callable[[dict], bool],
    include_boundary: bool = False,
) -> list[dict]:
    """Telemetry after the previous boundary sample, up to and including `until`."""
    filters = (FconRawSample.device_id == device_id, FconRawSample.endpoint == "telemetry")
    return await since_boundary(db, FconRawSample, filters, until, is_boundary, include_boundary)
