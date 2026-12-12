"""The attribute names and value shapes ha-fordpass really sends, through the adapter.

Metrics attributes are `{"value": N}` wrappers, the pack current is
`xevBatteryIoCurrent`, and the outside temperature is `outsideTemperature`,
not the `ambientTemp` attribute that goes stale.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from db.models.battery_status import EVBatteryStatus
from db.models.charging_session import EVChargingSession
from db.models.trip_metrics import EVTripMetrics
from db.models.vehicle_status import EVVehicleStatus
from web.services.pipeline.context import IngestContext
from web.services.sources.ford.ha_fordpass.adapter import ingest_event

pytestmark = [pytest.mark.ha_sim, pytest.mark.db]

DEVICE = "SHAPEVIN"
METRICS = f"sensor.fordpass_{DEVICE}_metrics"
CHARGE_LOG = f"sensor.fordpass_{DEVICE}_energytransferlogentry"
READ_AT = datetime(2026, 8, 25, 13, 52, 34, tzinfo=UTC)
CTX = IngestContext("ha_fordpass", 1, {"length": "mi", "temperature": "°F"})


def _metrics_state(**metrics) -> dict:
    """Ford's metrics as the integration passes them through, each one wrapped."""
    stamp = READ_AT.strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "entity_id": METRICS,
        "state": len(metrics),
        "last_changed": READ_AT.isoformat(),
        "last_updated": READ_AT.isoformat(),
        "attributes": {
            "friendly_name": "fordpass Metrics",
            **{
                key: {"updateTime": stamp, "oemCorrelationId": "1715", "value": value}
                for key, value in metrics.items()
            },
        },
    }


async def _all(db, model) -> list:
    return list((await db.execute(select(model).where(model.device_id == DEVICE))).scalars())


async def test_wrapped_metrics_fill_the_battery_columns(db_session):
    """Reading a wrapper as a number once wrote an all-NULL row on every event."""
    state = _metrics_state(
        xevBatteryRange=343.9,
        xevBatteryMaximumRange=418.0,
        xevBatteryCapacity=131000,
        xevBatteryStateOfCharge=96.0,
        xevBatteryActualStateOfCharge=91.0,
        xevBatteryVoltage=390.0,
    )

    await ingest_event(METRICS, state, CTX, db_session)

    (battery,) = await _all(db_session, EVBatteryStatus)
    assert (battery.hv_battery_range, battery.hv_battery_max_range) == (343.9, 418.0)
    assert battery.hv_battery_capacity == pytest.approx(131.0)
    assert (battery.hv_battery_soc, battery.hv_battery_actual_soc) == (96.0, 91.0)
    assert battery.hv_battery_voltage == 390.0


async def test_metrics_with_no_battery_values_write_no_battery_row(db_session):
    await ingest_event(METRICS, _metrics_state(odometer=42000.0, speed=0.0), CTX, db_session)

    assert await _all(db_session, EVBatteryStatus) == []
    assert len(await _all(db_session, EVVehicleStatus)) == 1


async def test_wrapped_regen_reaches_the_trip_that_just_ended(db_session):
    a_minute_before = READ_AT.replace(minute=51)
    db_session.add(EVTripMetrics(
        trip_id=uuid.uuid4(), device_id=DEVICE, end_time=a_minute_before,
        recorded_at=a_minute_before, distance=19.0, source_system="ha_fordpass",
    ))
    await db_session.flush()
    state = _metrics_state(
        xevBatteryRange=343.9, tripXevBatteryRangeRegenerated=2.1, tripXevBatteryChargeRegenerated=85,
    )

    await ingest_event(METRICS, state, CTX, db_session)

    (trip,) = await _all(db_session, EVTripMetrics)
    assert (trip.range_regenerated, trip.charge_regenerated) == (2.1, 85)


async def test_pack_current_is_xev_battery_io_current_and_power_is_volts_times_amps(db_session):
    state = _metrics_state(xevBatteryVoltage=390.0, xevBatteryIoCurrent=-52.4)

    await ingest_event(METRICS, state, CTX, db_session)

    (battery,) = await _all(db_session, EVBatteryStatus)
    # 390.0 V x -52.4 A = -20.436 kW.
    assert (battery.hv_battery_amperage, battery.hv_battery_kw) == (-52.4, -20.436)


async def test_amperage_and_power_keys_ford_never_sends_are_ignored(db_session):
    state = _metrics_state(xevBatteryAmperage=5.0, xevBatteryPower=1950)

    assert await ingest_event(METRICS, state, CTX, db_session) == []

    assert await _all(db_session, EVBatteryStatus) == []


async def test_outside_temperature_is_the_metric_not_the_stale_ambient_temp(db_session):
    """`ambientTemp` sat frozen for weeks on a live vehicle while the real reading moved."""
    await ingest_event(
        METRICS, _metrics_state(outsideTemperature=30.0, ambientTemp=0.0), CTX, db_session
    )
    (vehicle,) = await _all(db_session, EVVehicleStatus)
    assert vehicle.outside_temperature == 30.0

    # A charge that ended eight minutes earlier takes its temperature from that row.
    charge_log = {
        "entity_id": CHARGE_LOG,
        "state": "23.5",
        "last_changed": "2026-08-25T14:00:00+00:00",
        "last_updated": "2026-08-25T14:00:00+00:00",
        "attributes": {
            "energyConsumed": 23.5,
            "chargerType": "AC_BASIC",
            "energyTransferDuration": {
                "begin": "2026-08-25T12:52:00+00:00",
                "end": "2026-08-25T13:44:00+00:00",
                "totalTime": 3120,
            },
            "stateOfCharge": {"firstSOC": 56.0, "lastSOC": 80.0},
        },
    }
    await ingest_event(CHARGE_LOG, charge_log, CTX, db_session)

    (session,) = await _all(db_session, EVChargingSession)
    # The start is an hour from the reading, so it has no temperature at all.
    assert (session.ambient_temp_start, session.ambient_temp_end) == (None, 30.0)


async def test_a_charge_log_with_only_home_assistants_own_attributes_records_nothing(db_session):
    state = {
        "entity_id": CHARGE_LOG,
        "state": "unknown",
        "attributes": {"friendly_name": "Energy Transfer Log", "icon": "mdi:ev-station"},
    }

    for _ in range(2):
        assert await ingest_event(CHARGE_LOG, state, CTX, db_session) == []

    assert await _all(db_session, EVChargingSession) == []
