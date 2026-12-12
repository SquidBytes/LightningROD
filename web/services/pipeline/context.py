"""Per-runtime facts a parser or writer needs about where a payload came from."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class IngestContext:
    """Built once per runtime and passed to every parse; nothing about a source lives in a module."""

    source_system: str
    config_id: int | None = None
    # Home Assistant's unit_system, as it reports or archived it. Only Home
    # Assistant localizes values; None means the payload is SI.
    unit_system: Any = None
