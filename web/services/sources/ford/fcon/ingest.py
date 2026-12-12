"""Where polled FordConnect responses go: archive first, then parse."""

from __future__ import annotations

import logging
from typing import Any

from db.engine import AsyncSessionLocal
from web.services.pipeline.context import IngestContext
from web.services.pipeline.observation import Observation
from web.services.sources.ford.fcon import adapter
from web.services.sources.ford.fcon.raw_store import fcon_raw_archive, utc_now

logger = logging.getLogger("lightningrod.sources.fcon.ingest")


async def store_sample(ctx: IngestContext, endpoint: str, payload: Any) -> list[Observation]:
    """Archive one response; parse it only if it is new.

    Separate commits: a parse failure must not lose the raw copy it would be
    re-parsed from.
    """
    if not isinstance(payload, dict) or ctx.config_id is None:
        return []
    observations: list[Observation] = []
    async with AsyncSessionLocal.begin() as db:
        is_new = await fcon_raw_archive.store(db, ctx.config_id, endpoint, payload, utc_now())
    if is_new:
        async with AsyncSessionLocal.begin() as db:
            observations = await adapter.process_sample(endpoint, payload, db, ctx)
    try:
        await fcon_raw_archive.prune()
    except Exception:
        logger.exception("fcon raw archive prune failed")
    return observations
