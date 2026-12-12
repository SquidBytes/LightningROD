# Data Sources

**AUTO-GENERATED — DO NOT EDIT.** Run `uv run python scripts/gen_data_sources_doc.py` to refresh.

Every field ingested by LightningROD is declared in a source adapter's
`DATA_MAP` registry. This page reflects that registry at commit time and is
the observable record of how each value is mapped and converted.

## fcon

| Source Entity | Source Field | Source Unit | DB Table | DB Column | DB Unit | Notes |
|---|---|---|---|---|---|---|
| `telemetry` | `acceleratorPedalPosition` | `%` | `ev_vehicle_status` | `accelerator_position` | `%` |  |
| `telemetry` | `batteryLoadStatus` | `enum` | `ev_battery_status` | `lv_load_status` | `enum` | 12V |
| `telemetry` | `batteryStateOfCharge` | `%` | `ev_battery_status` | `lv_battery_level` | `%` | 12V |
| `telemetry` | `batteryVoltage` | `V` | `ev_battery_status` | `lv_battery_voltage` | `V` | 12V |
| `telemetry` | `brakeTorque` | `Nm` | `ev_vehicle_status` | `brake_torque` | `Nm` |  |
| `telemetry` | `doorLockStatus` | `list` | `ev_vehicle_status` | `door_lock_status` | `list` |  |
| `telemetry` | `gearLeverPosition` | `enum` | `ev_vehicle_status` | `gear_position` | `enum` |  |
| `telemetry` | `ignitionStatus` | `enum` | `ev_vehicle_status` | `ignition_status` | `enum` |  |
| `telemetry` | `odometer` | `km` | `ev_vehicle_status` | `odometer` | `km` | Clamped so it never runs backwards |
| `telemetry` | `outsideTemperature` | `degC` | `ev_vehicle_status` | `outside_temperature` | `degC` | Not ambientTemp, which is unreliable |
| `telemetry` | `seatBeltStatus` | `list` | `ev_vehicle_status` | `seatbelt_status` | `list` |  |
| `telemetry` | `speed` | `kmh` | `ev_vehicle_status` | `speed` | `km/h` |  |
| `telemetry` | `tirePressure` | `list` | `ev_vehicle_status` | `tire_pressure` | `list` | kPa per wheel |
| `telemetry` | `torqueAtTransmission` | `Nm` | `ev_vehicle_status` | `torque_at_transmission` | `Nm` |  |
| `telemetry` | `wheelTorqueStatus` | `enum` | `ev_vehicle_status` | `wheel_torque_status` | `enum` |  |
| `telemetry` | `xevBatteryActualStateOfCharge` | `%` | `ev_battery_status` | `hv_battery_actual_soc` | `%` |  |
| `telemetry` | `xevBatteryCapacity` | `kWh` | `ev_battery_status` | `hv_battery_capacity` | `kWh` | Wh on some firmware; a value of 1000 or more is taken as Wh |
| `telemetry` | `xevBatteryIoCurrent` | `A` | `ev_battery_status` | `hv_battery_amperage` | `A` | Negative while charging |
| `telemetry` | `xevBatteryMaximumRange` | `km` | `ev_battery_status` | `hv_battery_max_range` | `km` |  |
| `telemetry` | `xevBatteryPerformanceStatus` | `enum` | `ev_battery_status` | `performance_status` | `enum` |  |
| `telemetry` | `xevBatteryRange` | `km` | `ev_battery_status` | `hv_battery_range` | `km` |  |
| `telemetry` | `xevBatteryStateOfCharge` | `%` | `ev_battery_status` | `hv_battery_soc` | `%` |  |
| `telemetry` | `xevBatteryTemperature` | `degC` | `ev_battery_status` | `hv_battery_temperature` | `degC` |  |
| `telemetry` | `xevBatteryVoltage` | `V` | `ev_battery_status` | `hv_battery_voltage` | `V` |  |
| `telemetry` | `xevTractionMotorCurrent` | `A` | `ev_battery_status` | `motor_amperage` | `A` |  |
| `telemetry` | `xevTractionMotorVoltage` | `V` | `ev_battery_status` | `motor_voltage` | `V` |  |
| `telemetry` | `yawRate` | `deg/s` | `ev_vehicle_status` | `yaw_rate` | `deg/s` |  |

## ha_fordpass

| Source Entity | Source Field | Source Unit | DB Table | DB Column | DB Unit | Notes |
|---|---|---|---|---|---|---|
| `sensor.fordpass_{vin}_energytransferlogentry` | `energyConsumed` | `kWh` | `ev_charging_session` | `energy_kwh` | `kWh` |  |
| `sensor.fordpass_{vin}_energytransferlogentry` | `energyTransferDuration.totalTime` | `s` | `ev_charging_session` | `charge_duration_seconds` | `s` |  |
| `sensor.fordpass_{vin}_energytransferlogentry` | `plugDetails.totalDistanceAdded` | `km` | `ev_charging_session` | `distance_added` | `km` | The one value ha-fordpass converts to the Home Assistant unit system |
| `sensor.fordpass_{vin}_energytransferlogentry` | `plugDetails.totalPluggedInTime` | `s` | `ev_charging_session` | `plugged_in_duration_seconds` | `s` |  |
| `sensor.fordpass_{vin}_energytransferlogentry` | `power.max` | `W` | `ev_charging_session` | `max_power` | `kW` |  |
| `sensor.fordpass_{vin}_energytransferlogentry` | `power.min` | `W` | `ev_charging_session` | `min_power` | `kW` |  |
| `sensor.fordpass_{vin}_energytransferlogentry` | `power.weightedAverage` | `W` | `ev_charging_session` | `charging_kw` | `kW` |  |
| `sensor.fordpass_{vin}_energytransferlogentry` | `stateOfCharge.firstSOC` | `%` | `ev_charging_session` | `start_soc` | `%` |  |
| `sensor.fordpass_{vin}_energytransferlogentry` | `stateOfCharge.lastSOC` | `%` | `ev_charging_session` | `end_soc` | `%` |  |
| `sensor.fordpass_{vin}_events` | `xev-key-off-trip-segment-data.ambient_temperature` | `degC` | `ev_trip_metrics` | `ambient_temp` | `degC` |  |
| `sensor.fordpass_{vin}_events` | `xev-key-off-trip-segment-data.cabin_temperature` | `degC` | `ev_trip_metrics` | `cabin_temp` | `degC` |  |
| `sensor.fordpass_{vin}_events` | `xev-key-off-trip-segment-data.distance_traveled` | `km` | `ev_trip_metrics` | `distance` | `km` |  |
| `sensor.fordpass_{vin}_events` | `xev-key-off-trip-segment-data.energy_consumed` | `Wh` | `ev_trip_metrics` | `energy_consumed` | `kWh` |  |
| `sensor.fordpass_{vin}_events` | `xev-key-off-trip-segment-data.outside_air_ambient_temperature` | `degC` | `ev_trip_metrics` | `outside_air_temp` | `degC` |  |
| `sensor.fordpass_{vin}_events` | `xev-key-off-trip-segment-data.trip_duration` | `s` | `ev_trip_metrics` | `duration` | `s` |  |
| `sensor.fordpass_{vin}_metrics` | `acceleratorPedalPosition` | `%` | `ev_vehicle_status` | `accelerator_position` | `%` |  |
| `sensor.fordpass_{vin}_metrics` | `accumulated-acceleration-coaching-score` | `%` | `ev_trip_metrics` | `acceleration_score` | `%` |  |
| `sensor.fordpass_{vin}_metrics` | `accumulated-deceleration-coaching-score` | `%` | `ev_trip_metrics` | `deceleration_score` | `%` |  |
| `sensor.fordpass_{vin}_metrics` | `accumulated-vehicle-speed-cruising-coaching-score` | `%` | `ev_trip_metrics` | `speed_score` | `%` |  |
| `sensor.fordpass_{vin}_metrics` | `batteryLoadStatus` | `enum` | `ev_battery_status` | `lv_load_status` | `enum` | 12V |
| `sensor.fordpass_{vin}_metrics` | `batteryStateOfCharge` | `%` | `ev_battery_status` | `lv_battery_level` | `%` | 12V |
| `sensor.fordpass_{vin}_metrics` | `batteryVoltage` | `V` | `ev_battery_status` | `lv_battery_voltage` | `V` | 12V |
| `sensor.fordpass_{vin}_metrics` | `brakeTorque` | `Nm` | `ev_vehicle_status` | `brake_torque` | `Nm` |  |
| `sensor.fordpass_{vin}_metrics` | `custom:vehicle-electrical-efficiency` | `%` | `ev_trip_metrics` | `electrical_efficiency` | `%` |  |
| `sensor.fordpass_{vin}_metrics` | `doorLockStatus` | `list` | `ev_vehicle_status` | `door_lock_status` | `list` |  |
| `sensor.fordpass_{vin}_metrics` | `gearLeverPosition` | `enum` | `ev_vehicle_status` | `gear_position` | `enum` |  |
| `sensor.fordpass_{vin}_metrics` | `ignitionStatus` | `enum` | `ev_vehicle_status` | `ignition_status` | `enum` |  |
| `sensor.fordpass_{vin}_metrics` | `odometer` | `km` | `ev_vehicle_status` | `odometer` | `km` | Clamped so it never runs backwards |
| `sensor.fordpass_{vin}_metrics` | `outsideTemperature` | `degC` | `ev_vehicle_status` | `outside_temperature` | `degC` | Not ambientTemp, which is unreliable |
| `sensor.fordpass_{vin}_metrics` | `seatBeltStatus` | `list` | `ev_vehicle_status` | `seatbelt_status` | `list` |  |
| `sensor.fordpass_{vin}_metrics` | `speed` | `kmh` | `ev_vehicle_status` | `speed` | `km/h` |  |
| `sensor.fordpass_{vin}_metrics` | `tirePressure` | `list` | `ev_vehicle_status` | `tire_pressure` | `list` | kPa per wheel |
| `sensor.fordpass_{vin}_metrics` | `torqueAtTransmission` | `Nm` | `ev_vehicle_status` | `torque_at_transmission` | `Nm` |  |
| `sensor.fordpass_{vin}_metrics` | `tripXevBatteryChargeRegenerated` | `%` | `ev_trip_metrics` | `charge_regenerated` | `%` | Estimated electrical charge recovered through regeneration during the trip, per Ford's data dictionary |
| `sensor.fordpass_{vin}_metrics` | `tripXevBatteryRangeRegenerated` | `km` | `ev_trip_metrics` | `range_regenerated` | `km` |  |
| `sensor.fordpass_{vin}_metrics` | `wheelTorqueStatus` | `enum` | `ev_vehicle_status` | `wheel_torque_status` | `enum` |  |
| `sensor.fordpass_{vin}_metrics` | `xevBatteryActualStateOfCharge` | `%` | `ev_battery_status` | `hv_battery_actual_soc` | `%` |  |
| `sensor.fordpass_{vin}_metrics` | `xevBatteryCapacity` | `kWh` | `ev_battery_status` | `hv_battery_capacity` | `kWh` | Wh on some firmware; a value of 1000 or more is taken as Wh |
| `sensor.fordpass_{vin}_metrics` | `xevBatteryIoCurrent` | `A` | `ev_battery_status` | `hv_battery_amperage` | `A` | Negative while charging |
| `sensor.fordpass_{vin}_metrics` | `xevBatteryMaximumRange` | `km` | `ev_battery_status` | `hv_battery_max_range` | `km` |  |
| `sensor.fordpass_{vin}_metrics` | `xevBatteryPerformanceStatus` | `enum` | `ev_battery_status` | `performance_status` | `enum` |  |
| `sensor.fordpass_{vin}_metrics` | `xevBatteryRange` | `km` | `ev_battery_status` | `hv_battery_range` | `km` |  |
| `sensor.fordpass_{vin}_metrics` | `xevBatteryStateOfCharge` | `%` | `ev_battery_status` | `hv_battery_soc` | `%` |  |
| `sensor.fordpass_{vin}_metrics` | `xevBatteryTemperature` | `degC` | `ev_battery_status` | `hv_battery_temperature` | `degC` |  |
| `sensor.fordpass_{vin}_metrics` | `xevBatteryVoltage` | `V` | `ev_battery_status` | `hv_battery_voltage` | `V` |  |
| `sensor.fordpass_{vin}_metrics` | `xevTractionMotorCurrent` | `A` | `ev_battery_status` | `motor_amperage` | `A` |  |
| `sensor.fordpass_{vin}_metrics` | `xevTractionMotorVoltage` | `V` | `ev_battery_status` | `motor_voltage` | `V` |  |
| `sensor.fordpass_{vin}_metrics` | `yawRate` | `deg/s` | `ev_vehicle_status` | `yaw_rate` | `deg/s` |  |

## ha_gas_price

_No mappings registered._
