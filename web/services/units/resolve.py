"""The unit a mapped value arrives in. Declared on the mapping row, never inferred."""

from __future__ import annotations

from typing import Any

from web.services.pipeline.context import IngestContext
from web.services.units.data_map import DataMapping
from web.services.units.families import FAMILY_OF_UNIT, UNIT_FOR_FAMILY
from web.services.units.to_metric import to_metric

_SYSTEMS = {
    "metric": {"metric", "si", "km", "m", "°c", "c", "degc", "celsius"},
    "imperial": {"imperial", "us", "us_customary", "mi", "ft", "°f", "f", "degf", "fahrenheit"},
}
# Which key of Home Assistant's unit_system dict speaks for a unit family.
_SYSTEM_KEY = {"distance": "length", "speed": "length", "temperature": "temperature"}


def unit_system_family(unit_system: Any, family: str | None) -> str | None:
    """`metric` or `imperial` for one unit family; None when Home Assistant did not say."""
    if isinstance(unit_system, dict):
        unit_system = unit_system.get(_SYSTEM_KEY.get(family or "", ""))
    token = str(unit_system).strip().lower() if unit_system is not None else ""
    return next((name for name, tokens in _SYSTEMS.items() if token in tokens), None)


def resolve_unit(mapping: DataMapping, ctx: IngestContext) -> str | None:
    """The source unit of one value; None means it must be dropped."""
    if not mapping.ha_unit_system_converted:
        return mapping.source_unit
    family = FAMILY_OF_UNIT.get(mapping.source_unit)
    system = unit_system_family(ctx.unit_system, family)
    return UNIT_FOR_FAMILY.get((family or "", system or ""))


def convert(mapping: DataMapping, raw: Any, ctx: IngestContext) -> float | None:
    """`raw` in the column's metric unit; None when it has no number or no unit."""
    unit = resolve_unit(mapping, ctx)
    return to_metric(raw, unit) if unit is not None else None
