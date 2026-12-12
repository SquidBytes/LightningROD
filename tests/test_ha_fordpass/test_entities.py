"""parse_entity_id: the one place a fordpass entity id is taken apart."""

from __future__ import annotations

import pytest

from web.services.sources.ford.ha_fordpass.entities import (
    TRACKER_PREFIX,
    FordpassEntity,
    parse_entity_id,
)


def test_sensor_id_splits_into_device_and_slug():
    assert parse_entity_id("sensor.fordpass_yourvin0001_metrics") == FordpassEntity(
        "yourvin0001", "metrics"
    )


def test_the_slug_is_what_follows_the_last_underscore():
    assert parse_entity_id("sensor.fordpass_YOUR_VIN_events") == FordpassEntity("YOUR_VIN", "events")


@pytest.mark.parametrize(
    "entity_id",
    [None, "", "sensor.gas_station_regular", "sensor.fordpass_yourvin0001", "sensor.fordpass__soc",
     "device_tracker.fordpass_yourvin0001_tracker"],
)
def test_anything_else_is_not_a_fordpass_sensor(entity_id):
    assert parse_entity_id(entity_id) is None


def test_device_tracker_is_read_only_when_asked_for():
    entity = parse_entity_id("device_tracker.fordpass_yourvin0001_tracker", (TRACKER_PREFIX,))

    assert entity == FordpassEntity("yourvin0001", "tracker")
