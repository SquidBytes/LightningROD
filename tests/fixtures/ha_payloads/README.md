# HA Payload Fixtures

PII-scrubbed Home Assistant states from the ha-fordpass integration.

| File | Shape | Used for |
| ---- | ----- | -------- |
| `*_ha_*_vehicle.json` (four) | `{entity_id: state, ...}`, as HA's `get_states` returns | The unit-ingestion matrix |
| `charge_log_numeric.json` | One `energytransferlogentry` state | A full charge log as Ford sends it |
| `charge_log_unavailable.json` | One `energytransferlogentry` state | The entity with no log entry (`unavailable`) |

Every state has `entity_id`, `state`, `attributes`, `last_changed` and `last_updated`.

## PII Policy

No fixture holds anything that identifies a person or a vehicle:

| Field type   | Placeholder                                   |
| ------------ | --------------------------------------------- |
| VIN          | `YOUR_VIN` (never a real 17-character VIN)    |
| GPS lat/lon  | `0.0` / `0.0`                                 |
| Address      | `123 Example St`, `Anytown`, `XX`             |
| Network name | `ExampleNet`, `Example Charger`               |

## What LightningROD reads

Three entities, each a Ford payload that ha-fordpass passes through:

| Entity | Holds | Units |
| ------ | ----- | ----- |
| `sensor.fordpass_YOUR_VIN_metrics` | Ford's metrics dict: status rows, position, regen and scores | Always SI |
| `sensor.fordpass_YOUR_VIN_events` | Ford's trip record | Always SI |
| `sensor.fordpass_YOUR_VIN_energytransferlogentry` | Ford's log of the last finished charge | SI, except `plugDetails.totalDistanceAdded` |

The matrix fixtures also carry `soc`, `elveh`, `elvehcharging`, `outsidetemp`
and `cabintemperature`. They only repeat what `metrics` holds, in units that
depend on Home Assistant and on the vehicle's display setting, so they are
**not read**. They stay in the fixtures so the tests can feed them through
and prove they change nothing.

## Matrix Key

Filenames follow `{ha_unit_system}_ha_{vehicle_display}_vehicle.json`. Tests
ingest each one under the unit system its Home Assistant reports.

| Fixture                             | HA `unit_system`                        | `displaySystemOfMeasure` | `totalDistanceAdded` |
| ----------------------------------- | --------------------------------------- | ------------------------ | -------------------- |
| `metric_ha_metric_vehicle.json`     | `{"length": "km", "temperature": "°C"}` | `METRIC`                 | `103` (km)           |
| `metric_ha_imperial_vehicle.json`   | `{"length": "km", "temperature": "°C"}` | `IMPERIAL`               | `103` (km)           |
| `imperial_ha_metric_vehicle.json`   | `{"length": "mi", "temperature": "°F"}` | `METRIC`                 | `64` (mi)            |
| `imperial_ha_imperial_vehicle.json` | `{"length": "mi", "temperature": "°F"}` | `IMPERIAL`               | `64` (mi)            |

`metric_ha_imperial_vehicle.json` is the setup of the user who reported the
1.6x double-conversion bugs.

### What every matrix fixture must hold

- **`metrics`**: every attribute is value-wrapped,
  `{"updateTime": ..., "value": <scalar>}` (some also carry
  `oemCorrelationId`), and the state is the number of metrics. ha-fordpass
  ignores the unit system for this entity, so every attribute is identical in
  all four fixtures, except `displaySystemOfMeasure`, which is the vehicle's
  display setting and follows the second half of the filename.
  `xevBatteryRange` is 260 and `xevBatteryMaximumRange` 418, both km.
  `xevBatteryCapacity` is 131000 (Wh). Pack current is `xevBatteryIoCurrent`;
  Ford sends no `xevBatteryAmperage` and no pack-power metric. Regen is
  `tripXevBatteryRangeRegenerated` and `tripXevBatteryChargeRegenerated`.
- **`events`**: the trip record sits under
  `customEvents["xev-key-off-trip-segment-data"]`. It carries its own
  `updateTime` (when the drive ended, `11:45`) beside `oemData`; the entity's
  `last_changed` (`12:00`) is only when Home Assistant delivered it. The trip
  is a JSON **string** in `oemData.trip_data.stringArrayValue` with
  `distance_traveled` (19 km), `energy_consumed` (7600 Wh), `trip_duration`
  (1800 s) and `ambient_temperature` / `cabin_temperature` /
  `outside_air_ambient_temperature` (°C). The record never makes a trip on
  its own: it adds its detail to the trip already folded from `metrics`.
- **`energytransferlogentry`**: the state is the energy in kWh as a numeric
  string (`"36.5"`). `plugDetails.totalDistanceAdded` is the one value
  ha-fordpass converts to the Home Assistant unit system: 103 on metric HA, 64
  on imperial HA, both stored as 103 km. Everything else is SI: energy in kWh,
  power in W, durations in seconds. The log carries **no temperatures**; a
  session's temperatures come from the `metrics` status rows nearest each end
  of the charge.
- **Entities not read**: `elveh` (state and trip attributes localized by
  ha-fordpass; the state's `unit_of_measurement` follows the vehicle display,
  not HA), `soc`, `elvehcharging`, `outsidetemp` (its `ambientTemp` attribute
  is a stale mirror, fixed at a value the state never takes) and
  `cabintemperature`.

## Oracle Values

What must be stored after ingesting any of the four matrix fixtures:

| Stored column | Value | From |
| ------------- | ----- | ---- |
| `ev_battery_status.hv_battery_range` | 260 km | `metrics.xevBatteryRange` |
| `ev_battery_status.hv_battery_max_range` | 418 km (260 mi) | `metrics.xevBatteryMaximumRange` |
| `ev_battery_status.hv_battery_capacity` | 131 kWh | `metrics.xevBatteryCapacity` |
| `ev_charging_session.distance_added` | 103 km (64 mi) | `energytransferlogentry.plugDetails.totalDistanceAdded` |
| `ev_trip_metrics.distance` | 19 km, once a drive ending at 11:45 is stored | `events` trip record |

`tests/test_integration/test_unit_ingestion_matrix.py` asserts these;
`tests/test_integration/test_reporter_regressions.py` holds the reported bugs.

## How to Add a New Fixture

1. Capture a real HA `get_states` payload from your install. The `metrics` and
   `events` entities ship disabled; enable them in the HA entity registry
   before capturing.
2. **Scrub PII**: replace the 17-character VIN with `YOUR_VIN` in every entity
   id and friendly name. Zero the GPS (`0.0`/`0.0`). Use the generic address.
3. Place the new file under `tests/fixtures/ha_payloads/`.
4. Run `grep -rE '[0-9][A-HJ-NPR-Z0-9]{16}' tests/fixtures/ha_payloads/`; it
   must return nothing.
5. A new matrix fixture is named `{ha}_ha_{vehicle}_vehicle.json`; add it to
   the matrix table above and to `MATRIX` in `test_unit_ingestion_matrix.py`.
