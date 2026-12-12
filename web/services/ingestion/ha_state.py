"""Reading a Home Assistant state object."""

from __future__ import annotations

import logging
from datetime import datetime

from web.util.timestamps import parse_iso

logger = logging.getLogger("lightningrod.ingestion.ha_state")


def event_timestamp(
    new_state: dict | None, keys: tuple[str, ...] = ("last_changed", "last_updated")
) -> datetime | None:
    """The first of `keys` that holds a timestamp.

    Home Assistant freezes last_changed while only attributes change, so a
    caller that must tell every update apart asks for last_updated first.
    """
    for key in keys:
        parsed = parse_iso((new_state or {}).get(key) or None, logger=logger)
        if parsed is not None:
            return parsed
    return None
