"""Replay archived Home Assistant events through the ingestion entry point.

The loop that reads `ha_raw_events` and feeds each event to the fordpass
adapter lives here once, shared by the archive repair operation and the
replay-and-diff harness.
"""

from __future__ import annotations

import logging
import traceback
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from db.models.raw_event import HARawEvent
from web.services.pipeline.context import IngestContext
from web.services.source_system import SourceSystem
from web.util.device_ids import redact, short_device
from web.util.timestamps import utc

logger = logging.getLogger("lightningrod.repair.replay_core")

FETCH_BATCH = 1000

Dispatch = Callable[["ArchivedEvent", IngestContext, AsyncSession], Awaitable[Any]]


@dataclass(frozen=True)
class ArchivedEvent:
    """One archived state and the config it must be read under (None if unknown)."""

    recorded_at: datetime
    entity_id: str
    payload: dict[str, Any]
    ha_config: dict[str, Any] | None

    @classmethod
    def from_row(cls, row: HARawEvent) -> ArchivedEvent:
        return cls(
            utc(row.recorded_at),
            row.entity_id,
            row.payload,
            {"unit_system": row.ha_unit_system} if row.ha_unit_system else None,
        )


@dataclass
class ReplayFailure:
    """Failed dispatches of one slug with one exception class; `example` is device-free."""

    slug: str
    exception: str
    count: int = 0
    example: str = ""


@dataclass
class ReplayStats:
    replayed: int = 0
    errors: int = 0
    failures: list[ReplayFailure] = field(default_factory=list)

    def record_failure(self, slug: str, exception: str, example: str) -> None:
        self.errors += 1
        for failure in self.failures:
            if (failure.slug, failure.exception) == (slug, exception):
                failure.count += 1
                return
        self.failures.append(ReplayFailure(slug, exception, 1, example))


async def fetch_archive(
    db: AsyncSession,
    *,
    since: datetime | None = None,
    until: datetime | None = None,
    device_id: str | None = None,
    slugs: Iterable[str] | None = None,
) -> AsyncIterator[ArchivedEvent]:
    """Archived events ascending by (recorded_at, id), streamed a batch at a time."""
    filters = []
    if since is not None:
        filters.append(HARawEvent.recorded_at >= since)
    if until is not None:
        filters.append(HARawEvent.recorded_at <= until)
    if device_id is not None:
        filters.append(HARawEvent.device_id == device_id)
    if slugs is not None:
        filters.append(HARawEvent.slug.in_(tuple(slugs)))

    cursor: tuple[datetime, int] | None = None
    while True:
        stmt = (
            select(HARawEvent)
            .where(*filters)
            .order_by(HARawEvent.recorded_at, HARawEvent.id)
            .limit(FETCH_BATCH)
        )
        if cursor is not None:
            stmt = stmt.where(
                or_(
                    HARawEvent.recorded_at > cursor[0],
                    and_(
                        HARawEvent.recorded_at == cursor[0], HARawEvent.id > cursor[1]
                    ),
                )
            )
        rows = (await db.execute(stmt)).scalars().all()
        for row in rows:
            yield ArchivedEvent.from_row(row)
        if len(rows) < FETCH_BATCH:
            return
        cursor = (rows[-1].recorded_at, rows[-1].id)


async def _as_async(
    events: Iterable[ArchivedEvent] | AsyncIterator[ArchivedEvent],
) -> AsyncIterator[ArchivedEvent]:
    if hasattr(events, "__aiter__"):
        async for event in events:  # type: ignore[union-attr]
            yield event
    else:
        for event in events:  # type: ignore[union-attr]
            yield event


async def replay_events(
    events: Iterable[ArchivedEvent] | AsyncIterator[ArchivedEvent],
    db: AsyncSession,
    *,
    fallback_config: dict[str, Any] | None = None,
    config_id: int | None = None,
    dispatch: Dispatch | None = None,
    before_each: Callable[[ArchivedEvent], None] | None = None,
    log_prefix: str = "replay",
) -> ReplayStats:
    """Feed each event to the ingestion entry point; never raises past one event.

    An event is read under the unit system archived with it, else
    `fallback_config`'s. With neither, the one value Home Assistant localizes
    is dropped by the parser rather than guessed. `dispatch` replaces the
    adapter's `ingest_event` for callers that need a narrower write path.
    """
    # Lazy: the repair registry imports this package and must never pull in
    # the HA stack.
    from web.services.sources.ford.ha_fordpass.adapter import ingest_event
    from web.services.sources.ford.ha_fordpass.entities import parse_entity_id

    stats = ReplayStats()
    fallback = dict(fallback_config or {})
    async for event in _as_async(events):
        if before_each is not None:
            before_each(event)
        unit_system = (event.ha_config or fallback).get("unit_system")
        ctx = IngestContext(SourceSystem.HA_FORDPASS, config_id, unit_system)
        try:
            # A savepoint per event: a failed flush rolls back this event only
            # and leaves the session usable for the next one.
            async with db.begin_nested():
                if dispatch is None:
                    await ingest_event(event.entity_id, event.payload, ctx, db)
                else:
                    await dispatch(event, ctx, db)
            stats.replayed += 1
        except Exception as exc:
            # Entity ids carry the full device id; logs and reports show the
            # slug and the device suffix only, so the traceback is redacted too.
            entity = parse_entity_id(event.entity_id)
            slug, device_id = (entity.slug, entity.device_id) if entity else ("?", None)
            message = redact(f"{type(exc).__name__}: {exc}", device_id)
            logger.error(
                "%s: %s failed for %s: %s\n%s",
                log_prefix,
                slug,
                short_device(device_id),
                message,
                redact("".join(traceback.format_exception(exc)).rstrip(), device_id),
            )
            stats.record_failure(slug, type(exc).__name__, message)
    return stats


async def _archive_into(db: AsyncSession, event: ArchivedEvent) -> None:
    """Copy one archived event into `db`, where trips are folded from the archive."""
    # Lazy, like every import of the HA stack in this module.
    from web.services.ingestion.raw_archive import archive_scope, state_text

    device_id, slug = archive_scope(event.entity_id) or (None, None)
    db.add(
        HARawEvent(
            entity_id=event.entity_id,
            device_id=device_id,
            slug=slug,
            state=state_text(event.payload),
            payload=event.payload,
            ha_unit_system=(event.ha_config or {}).get("unit_system"),
            recorded_at=event.recorded_at,
            source_system=SourceSystem.HA_FORDPASS,
        )
    )
    await db.flush()


async def replay_archive(
    read_sessions: Callable[[], Any],
    db: AsyncSession,
    *,
    since: datetime | None = None,
    until: datetime | None = None,
    device_id: str | None = None,
    slugs: Iterable[str] | None = None,
    fallback_config: dict[str, Any] | None = None,
    copy_archive: bool = False,
) -> ReplayStats:
    """Replay an archive window into `db`; the caller commits it.

    `read_sessions` is a session factory for the archive. When that is
    another database than `db`, set `copy_archive`: each event is stored in
    `db` before it is ingested, because a trip is folded from the archived
    samples of its drive.
    """
    # Lazy, like every import of the HA stack in this module.
    from web.services.sources.ford.ha_fordpass.adapter import ingest_event

    async def copy_then_ingest(event: ArchivedEvent, ctx: IngestContext, session: AsyncSession):
        await _archive_into(session, event)
        await ingest_event(event.entity_id, event.payload, ctx, session)

    async with read_sessions() as archive:
        return await replay_events(
            fetch_archive(
                archive, since=since, until=until, device_id=device_id, slugs=slugs
            ),
            db,
            fallback_config=fallback_config,
            dispatch=copy_then_ingest if copy_archive else None,
            log_prefix="archive-replay",
        )
