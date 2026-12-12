"""Which stored fields a submitted edit form changed.

A form shows a stored value rounded, so it sends back a value that differs
from the stored one although the user never touched it. A field the form
shows cut instead (whole minutes) says so in its `Shown` conversion.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

from web.util.timestamps import utc

# Column -> (the form field that holds it, stored value -> the value the form shows).
Shown = Mapping[str, tuple[str, Callable[[float], float | None]]]


def _shows_as(stored: float | None, submitted: str) -> bool:
    """Whether `submitted` is `stored` rounded to the decimals the form sent."""
    if stored is None:
        return False
    try:
        number = float(submitted)
    except ValueError:
        return False
    places = len(submitted.partition(".")[2])
    return number == float(f"{stored:.{places}f}")


def changed_fields(
    before: Mapping[str, Any], row: Any, form: Mapping[str, Any], shown: Shown
) -> set[str]:
    """Columns of `row` that differ from `before` by more than the form's rounding."""
    changed = set()
    for column, old in before.items():
        new = utc(getattr(row, column))
        old = utc(old)
        if new == old:
            continue
        # Date and time inputs carry no seconds.
        if isinstance(old, datetime) and new == old.replace(second=0, microsecond=0):
            continue
        if isinstance(old, float):
            field, to_shown = shown.get(column, (column, float))
            if _shows_as(to_shown(old), str(form.get(field, ""))):
                continue
        changed.add(column)
    return changed
