"""The newest value a runtime saw for each mapped field, shown on /admin/data-sources."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from typing import Any

from web.services.pipeline.context import IngestContext
from web.services.units.data_map import DataMapping
from web.services.units.resolve import resolve_unit


class Diagnostics:
    """Owned by one runtime and read through its `health`; holds no rows, only the last sighting."""

    def __init__(self, data_map: Mapping[tuple[str, str], DataMapping]) -> None:
        # Field names are unique across one source's entities and endpoints.
        self._by_field = {m.source_field: m for m in data_map.values()}
        self._last_seen: dict[str, dict[str, Any]] = {}

    def record(self, observations: Iterable[Any], ctx: IngestContext) -> None:
        """Note the raw value behind each column the observations carry."""
        seen_at = datetime.now(UTC).isoformat()
        for obs in observations:
            for source_field, raw in getattr(obs, "raw", {}).items():
                mapping = self._by_field.get(source_field)
                if mapping is None:
                    continue
                self._last_seen[mapping.key] = {
                    "value": raw.get("value") if isinstance(raw, dict) else raw,
                    # None when the unit could not be resolved: the value was dropped.
                    "unit": resolve_unit(mapping, ctx),
                    "converted": obs.values.get(mapping.db_column),
                    "seen_at": seen_at,
                }

    def snapshot(self) -> dict[str, dict[str, Any]]:
        """DataMapping.key -> the last sighting."""
        return dict(self._last_seen)
