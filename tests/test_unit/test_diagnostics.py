"""Diagnostics: the last value a runtime saw for each mapped field."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from tests.test_ha_fordpass.states import (
    DEVICE,
    IMPERIAL,
    METRIC,
    charge_log_state,
    metrics_state,
)
from web.services.pipeline.context import IngestContext
from web.services.pipeline.observation import Observation
from web.services.sources.diagnostics import Diagnostics
from web.services.sources.ford.ha_fordpass.parser import (
    DATA_MAP,
    parse_energy_transfer,
    parse_metrics_entity,
)

pytestmark = pytest.mark.unit

T0 = datetime(2026, 8, 30, 7, 48, tzinfo=UTC)
NO_UNIT_SYSTEM = IngestContext("ha_fordpass", 3)
DISTANCE_ADDED = "ha_entity_id|sensor.fordpass_{vin}_energytransferlogentry|plugDetails.totalDistanceAdded"
MAX_POWER = "ha_entity_id|sensor.fordpass_{vin}_energytransferlogentry|power.max"
ODOMETER = "ha_entity_id|sensor.fordpass_{vin}_metrics|odometer"


def _charge(ctx: IngestContext, distance_added: float = 64) -> list:
    return parse_energy_transfer(charge_log_state(T0, distance_added=distance_added), DEVICE, ctx)


def test_keys_are_the_mappings_own():
    assert {DISTANCE_ADDED, MAX_POWER, ODOMETER} <= {m.key for m in DATA_MAP.values()}


def test_a_sighting_holds_the_raw_value_its_unit_the_stored_value_and_when():
    diagnostics = Diagnostics(DATA_MAP)
    before = datetime.now(UTC)

    diagnostics.record(_charge(IMPERIAL), IMPERIAL)

    seen = diagnostics.snapshot()[DISTANCE_ADDED]
    assert (seen["value"], seen["unit"]) == (64, "mi")
    assert seen["converted"] == pytest.approx(103, abs=0.01)
    assert before <= datetime.fromisoformat(seen["seen_at"]) <= datetime.now(UTC)
    # 11000 W, as charge_log_state sends it.
    power = diagnostics.snapshot()[MAX_POWER]
    assert (power["value"], power["unit"], power["converted"]) == (11000.0, "W", 11.0)


def test_a_wrapped_metric_is_recorded_as_its_value():
    diagnostics = Diagnostics(DATA_MAP)

    diagnostics.record(parse_metrics_entity(metrics_state(T0, "OFF", 1000.0), DEVICE, METRIC), METRIC)

    seen = diagnostics.snapshot()[ODOMETER]
    assert (seen["value"], seen["unit"], seen["converted"]) == (1000.0, "km", 1000.0)


def test_a_newer_sighting_replaces_the_older_one():
    diagnostics = Diagnostics(DATA_MAP)
    diagnostics.record(_charge(IMPERIAL, 64), IMPERIAL)

    diagnostics.record(_charge(METRIC, 120), METRIC)

    seen = diagnostics.snapshot()[DISTANCE_ADDED]
    assert (seen["value"], seen["unit"], seen["converted"]) == (120, "km", 120)


def test_a_value_whose_unit_cannot_be_resolved_is_recorded_with_no_unit():
    diagnostics = Diagnostics(DATA_MAP)

    diagnostics.record(_charge(NO_UNIT_SYSTEM), NO_UNIT_SYSTEM)

    seen = diagnostics.snapshot()[DISTANCE_ADDED]
    assert (seen["value"], seen["unit"], seen["converted"]) == (64, None, None)
    # The rest of the charge log does not depend on the unit system.
    assert diagnostics.snapshot()[MAX_POWER]["unit"] == "W"


def test_a_field_with_no_mapping_is_ignored():
    diagnostics = Diagnostics(DATA_MAP)
    observation = Observation(
        DEVICE, "ev_vehicle_status", T0, {"odometer": 1000.0}, "ha_fordpass",
        raw={"notAMappedField": 5, "odometer": {"value": 1000.0}},
    )

    diagnostics.record([observation], METRIC)

    assert set(diagnostics.snapshot()) == {ODOMETER}


def test_two_runtimes_do_not_share_sightings():
    first, second = Diagnostics(DATA_MAP), Diagnostics(DATA_MAP)

    first.record(_charge(IMPERIAL), IMPERIAL)

    assert DISTANCE_ADDED in first.snapshot()
    assert second.snapshot() == {}


def test_a_snapshot_is_a_copy():
    diagnostics = Diagnostics(DATA_MAP)
    diagnostics.record(_charge(IMPERIAL), IMPERIAL)

    diagnostics.snapshot().clear()

    assert DISTANCE_ADDED in diagnostics.snapshot()
