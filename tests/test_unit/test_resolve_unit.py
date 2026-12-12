"""resolve_unit: the unit a mapped value arrives in, from the mapping row and the context."""

from __future__ import annotations

import pytest

from web.services.pipeline.context import IngestContext
from web.services.units.data_map import DataMapping, SourceKind, SourceRef
from web.services.units.resolve import convert, resolve_unit

pytestmark = pytest.mark.unit

ENTITY = SourceRef("sensor.fordpass_{vin}_energytransferlogentry", SourceKind.HA_ENTITY)


def _mapping(unit: str = "km", *, localized: bool = False) -> DataMapping:
    return DataMapping(
        ENTITY, "plugDetails.totalDistanceAdded", unit, "ev_charging_session",
        "distance_added", "km", ha_unit_system_converted=localized,
    )


def _ctx(unit_system=None) -> IngestContext:
    return IngestContext("ha_fordpass", 1, unit_system)


def test_a_declared_unit_is_used_whatever_home_assistant_is_set_to():
    assert resolve_unit(_mapping("Wh"), _ctx({"length": "mi"})) == "Wh"


@pytest.mark.parametrize(
    ("unit_system", "unit"),
    [({"length": "mi", "temperature": "°F"}, "mi"), ({"length": "km"}, "km"),
     ("imperial", "mi"), ("metric", "km"), ("us_customary", "mi")],
)
def test_a_localized_value_takes_the_unit_of_the_home_assistant_system(unit_system, unit):
    assert resolve_unit(_mapping(localized=True), _ctx(unit_system)) == unit


@pytest.mark.parametrize("unit_system", [None, {}, {"mass": "kg"}, "klingon"])
def test_a_localized_value_with_no_known_system_has_no_unit(unit_system):
    assert resolve_unit(_mapping(localized=True), _ctx(unit_system)) is None


def test_64_miles_added_is_stored_as_103_km():
    assert convert(_mapping(localized=True), 64, _ctx({"length": "mi"})) == pytest.approx(103, abs=0.01)


def test_a_value_with_no_unit_is_dropped_not_guessed():
    assert convert(_mapping(localized=True), 64, _ctx(None)) is None


def test_watts_are_stored_as_kilowatts():
    assert convert(_mapping("W"), 10405.2, _ctx()) == pytest.approx(10.4052)


def test_units_that_are_already_si_pass_through():
    assert convert(_mapping("%"), "80", _ctx()) == 80.0


@pytest.mark.parametrize(
    ("declared", "unit"), [("degC", "degF"), ("kmh", "mph"), ("km", "mi")]
)
def test_each_unit_family_follows_its_own_part_of_the_unit_system(declared, unit):
    imperial = _ctx({"length": "mi", "temperature": "°F"})

    assert resolve_unit(_mapping(declared, localized=True), imperial) == unit
