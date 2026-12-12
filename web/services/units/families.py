"""Which family a unit belongs to, and the unit each Home Assistant system uses for it."""

from __future__ import annotations

# Unit -> family, for the units a source may declare.
FAMILY_OF_UNIT: dict[str, str] = {
    "km": "distance",
    "mi": "distance",
    "kmh": "speed",
    "mph": "speed",
    "degC": "temperature",
    "degF": "temperature",
    "F": "temperature",
    "kWh": "energy",
    "Wh": "energy",
    "kW": "power",
    "s": "duration",
    "seconds": "duration",
}

# (family, unit system) -> the unit Home Assistant emits for it.
UNIT_FOR_FAMILY: dict[tuple[str, str], str] = {
    ("distance", "metric"): "km",
    ("distance", "imperial"): "mi",
    ("speed", "metric"): "kmh",
    ("speed", "imperial"): "mph",
    ("temperature", "metric"): "degC",
    ("temperature", "imperial"): "degF",
}
