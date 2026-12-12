"""The unit-matrix fixtures' metrics entity, and the trip id a trip record is keyed by."""

import json
import uuid
from pathlib import Path

import pytest

from web.services.pipeline.trips import LIGHTNINGROD_TRIP_NAMESPACE, compute_trip_id
from web.services.sources.ford.metrics import parse_metrics

pytestmark = pytest.mark.unit

FIXTURES_DIR = Path(__file__).parent.parent / "fixtures" / "ha_payloads"
MATRIX = sorted(p.name for p in FIXTURES_DIR.glob("*_vehicle.json"))
# Added by Home Assistant; not part of Ford's metrics dict.
HA_INJECTED = ("friendly_name", "icon")


def _metrics(fixture: str) -> dict:
    payload = json.loads((FIXTURES_DIR / fixture).read_text())
    return payload["sensor.fordpass_YOUR_VIN_metrics"]["attributes"]


def test_the_matrix_has_four_fixtures():
    assert len(MATRIX) == 4


@pytest.mark.parametrize("fixture", MATRIX)
def test_metrics_ranges_are_kilometres_whatever_the_units(fixture):
    battery = next(r for r in parse_metrics(_metrics(fixture)) if r.table == "ev_battery_status")

    assert (battery.values["hv_battery_range"], battery.values["hv_battery_max_range"]) == (260, 418)


@pytest.mark.parametrize("fixture", MATRIX)
def test_every_metrics_attribute_is_value_wrapped(fixture):
    """ha-fordpass passes Ford's metrics dict through unchanged; a bare scalar is a fixture bug."""
    for key, value in _metrics(fixture).items():
        if key in HA_INJECTED:
            continue
        if key == "customMetrics":
            value = next(iter(value.values()))
        # Per-wheel and per-door metrics are lists of wrappers.
        wrapper = value[0] if isinstance(value, list) else value
        assert isinstance(wrapper, dict) and "value" in wrapper, key


@pytest.mark.parametrize("fixture", MATRIX)
def test_metrics_attributes_are_identical_across_the_unit_matrix(fixture):
    """The entity ignores Home Assistant's unit system; a difference is a converted passthrough."""
    # How the vehicle is set to display values: a setting, varied on purpose.
    varies_by_design = (*HA_INJECTED, "displaySystemOfMeasure")
    baseline = _metrics("metric_ha_metric_vehicle.json")
    attrs = _metrics(fixture)

    assert attrs.keys() == baseline.keys()
    for key, value in baseline.items():
        if key not in varies_by_design:
            assert attrs[key] == value, key


@pytest.mark.parametrize("fixture", MATRIX)
def test_display_system_of_measure_follows_the_vehicle_half_of_the_fixture_name(fixture):
    """Names read `{ha_unit_system}_ha_{vehicle_display}_vehicle`; both halves vary independently."""
    vehicle_display = fixture.split("_ha_")[1].removesuffix("_vehicle.json")

    assert _metrics(fixture)["displaySystemOfMeasure"]["value"] == vehicle_display.upper()


def test_compute_trip_id_is_the_same_for_the_same_drive():
    first = compute_trip_id("TESTVIN001", "2026-04-28T10:00:00Z")

    assert isinstance(first, uuid.UUID)
    assert first == compute_trip_id("TESTVIN001", "2026-04-28T10:00:00Z")


def test_compute_trip_id_is_none_without_a_device_or_a_time():
    assert compute_trip_id("TESTVIN001", None) is None
    assert compute_trip_id("", "2026-04-28T10:00:00Z") is None
    assert compute_trip_id(None, "2026-04-28T10:00:00Z") is None


def test_compute_trip_id_differs_by_device_and_by_time():
    ids = {
        compute_trip_id("TESTVIN001", "2026-04-28T10:00:00Z"),
        compute_trip_id("TESTVIN002", "2026-04-28T10:00:00Z"),
        compute_trip_id("TESTVIN001", "2026-04-28T10:00:01Z"),
    }

    assert len(ids) == 3


def test_the_trip_id_namespace_never_changes():
    """Every stored trip id made from a trip record is derived from it."""
    assert LIGHTNINGROD_TRIP_NAMESPACE == uuid.UUID("a1b2c3d4-e5f6-4a5b-9c8d-7e6f5a4b3c20")
