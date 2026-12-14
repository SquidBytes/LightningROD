"""Charge sessions folded from Ford `metrics` samples when the unplug sample arrives.

Nothing is held in memory: the samples of the charge are read back from the
source's own raw archive, so a restart mid-charge loses nothing.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any

from web.services.pipeline.derive import ChargeSample, derive_session
from web.services.sources.ford.samples import charge_sample

# (until, is_boundary) -> the source's stored payloads since the previous
# unplug, oldest first.
History = Callable[[datetime, Callable[[dict], bool]], Awaitable[list[dict]]]


def is_unplug(payload: dict) -> bool:
    sample = charge_sample(payload)
    return sample is not None and sample.unplugged


async def session_if_ended(
    payload: dict, history: History, until: datetime | None = None, *, archived_only: bool = False
) -> tuple[ChargeSample, dict[str, Any]] | None:
    """(the unplug sample, session columns) if this sample closes a charge.

    `payload` is `{"metrics": ..., "updateTime": ...}`; `until` is when the
    archive stored it, where that is not the payload's own time. With
    `archived_only`, a sample the archive does not hold closes nothing.
    """
    current = charge_sample(payload)
    if current is None or not current.unplugged:
        return None
    payloads = await history(until or current.at, is_unplug)
    samples = [s for p in payloads if (s := charge_sample(p)) is not None]
    if not samples or samples[-1].at != current.at:
        # This sample never reached the archive, so the walk began at the one
        # before it. If that one is an unplug too, what it collected is the
        # charge already stored, not a new one. Where the archive can be
        # switched off, every later sample would close the same charge again.
        if archived_only or (samples and samples[-1].unplugged):
            return None
        samples.append(current)
    fields = derive_session(samples)
    return (current, fields) if fields is not None else None
