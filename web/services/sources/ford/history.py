"""Read stored payloads back from a raw archive, newest first until a boundary."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import ColumnElement, select
from sqlalchemy.ext.asyncio import AsyncSession

# How far back an ending sample looks for the start it closes.
MAX_LOOKBACK = timedelta(days=14)
# Most ending samples follow another ending sample, so the first read is
# small; a real drive or charge doubles it up to the cap.
_FIRST_BATCH = 8
_MAX_BATCH = 200


async def since_boundary(
    db: AsyncSession,
    archive: Any,
    filters: tuple[ColumnElement[bool], ...],
    until: datetime,
    is_boundary: Callable[[dict], bool],
    include_boundary: bool = False,
) -> list[dict]:
    """Payloads after the previous boundary, up to and including `until`, oldest first.

    `archive` is a model with `payload` and `recorded_at`. The payload at
    `until` is included even when it is itself a boundary; the walk stops at
    the next boundary before it, which leads the list only when
    `include_boundary` is set.
    """
    collected: list[dict] = []
    floor = until - MAX_LOOKBACK
    cursor, include_cursor, batch = until, True, _FIRST_BATCH
    while True:
        bound = archive.recorded_at <= cursor if include_cursor else archive.recorded_at < cursor
        stmt = (
            select(archive.payload, archive.recorded_at)
            .where(*filters, archive.recorded_at >= floor, bound)
            .order_by(archive.recorded_at.desc())
            .limit(batch)
        )
        rows = (await db.execute(stmt)).all()
        for payload, recorded_at in rows:
            if collected and is_boundary(payload):
                if include_boundary:
                    collected.append(payload)
                return list(reversed(collected))
            collected.append(payload)
            cursor = recorded_at
        if len(rows) < batch:
            return list(reversed(collected))
        include_cursor, batch = False, min(batch * 2, _MAX_BATCH)
