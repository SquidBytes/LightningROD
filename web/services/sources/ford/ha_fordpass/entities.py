"""The only place a `sensor.fordpass_{vin}_{slug}` entity id is taken apart."""

from __future__ import annotations

import re
from dataclasses import dataclass

SENSOR_PREFIX = "sensor.fordpass_"
TRACKER_PREFIX = "device_tracker.fordpass_"
# Split at the last underscore: no ha-fordpass sensor slug contains one.
_ID = re.compile(r"(.+)_([^_]+)")


@dataclass(frozen=True)
class FordpassEntity:
    device_id: str
    slug: str

    @property
    def short_device(self) -> str:
        """Last four characters, for logs."""
        return self.device_id[-4:]


def parse_entity_id(
    entity_id: str | None, prefixes: tuple[str, ...] = (SENSOR_PREFIX,)
) -> FordpassEntity | None:
    """The device and slug of a fordpass entity id; None for any other id."""
    for prefix in prefixes:
        if entity_id and entity_id.startswith(prefix):
            match = _ID.fullmatch(entity_id[len(prefix):])
            return FordpassEntity(match.group(1), match.group(2)) if match else None
    return None
