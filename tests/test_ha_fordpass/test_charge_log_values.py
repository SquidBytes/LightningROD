"""Pure helpers the charge-log parser leans on: numbers, charger types, addresses."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from web.services.charge_types import normalize_charge_type
from web.services.pipeline.context import IngestContext
from web.services.sources.ford.ha_fordpass.parser import parse_energy_transfer
from web.util.numbers import safe_float

pytestmark = pytest.mark.unit


def _address_of(address: dict | None) -> str | None:
    """The address column of a charge log whose location has `address`."""
    state = {
        "state": "10.0",
        "attributes": {
            "energyTransferDuration": {"begin": datetime(2026, 4, 1, tzinfo=UTC).isoformat()},
            "location": {"address": address},
        },
    }
    (session,) = parse_energy_transfer(state, "YOUR_VIN", IngestContext("ha_fordpass"))
    return session.values.get("address")


def test_safe_float():
    assert safe_float("42.5") == 42.5
    assert safe_float(42) == 42.0
    assert safe_float(None) is None
    assert safe_float("not_a_number") is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("DC_FAST", "DC"), ("DC_COMBO", "DC"), ("DCFC", "DC"), ("DC", "DC"),
        ("AC_LEVEL_2", "AC"), ("AC_BASIC", "AC"), ("AC_LEVEL_1", "AC"), ("Level 2", "AC"),
        ("AC", "AC"),
        (None, None), ("", None), ("   ", None),
        # An unknown code is kept, uppercased, so it shows up when debugging.
        ("custom_type", "CUSTOM_TYPE"),
    ],
)
def test_charger_types_collapse_to_ac_or_dc(raw, expected):
    assert normalize_charge_type(raw) == expected


def test_address_joins_street_city_and_state():
    address = {"address1": "123 Main St", "city": "Portland", "state": "OR"}

    assert _address_of(address) == "123 Main St, Portland, OR"


def test_address_skips_missing_parts():
    assert _address_of({"city": "Portland", "state": "OR"}) == "Portland, OR"


@pytest.mark.parametrize("address", [None, {}])
def test_no_address_parts_means_no_address(address):
    assert _address_of(address) is None
