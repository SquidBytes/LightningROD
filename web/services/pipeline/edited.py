"""Fields the user set on a trip or charging session; nothing recalculated may change them."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from db.models.charging_session import EVChargingSession
from db.models.trip_metrics import EVTripMetrics

Record = EVChargingSession | EVTripMetrics


def is_edited(row: Record, field: str) -> bool:
    """Whether the user set `field` on this record."""
    return field in (row.edited_fields or ())


def mark_edited(row: Record, fields: Iterable[str]) -> None:
    """Record that the user set `fields`."""
    merged = sorted({*(row.edited_fields or ()), *fields})
    if merged != row.edited_fields:
        # A new list: the JSON column does not see a change made in place.
        row.edited_fields = merged


def unedited(row: Record, values: dict[str, Any]) -> dict[str, Any]:
    """`values` without the fields the user set."""
    return {field: value for field, value in values.items() if not is_edited(row, field)}
