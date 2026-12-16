# Home Assistant Integration

LightningROD connects to [Home Assistant](https://www.home-assistant.io/) through WebSocket and reads FordPass vehicle data from the [ha-fordpass](https://github.com/marq24/ha-fordpass) integration. This is the main way automatic charging session detection works.


## Prerequisites

- A running Home Assistant instance with [ha-fordpass](https://github.com/marq24/ha-fordpass) installed and configured
- The FordPass **Metrics** and **Events** entities enabled (see below)
- A **long-lived access token** from Home Assistant
- Network access between LightningROD and your Home Assistant instance

### Enable the Metrics and Events entities

!!! warning "Required"
    ha-fordpass creates `Metrics` and `Events` **disabled by default**. Until you
    enable them, LightningROD records charging sessions and nothing else.

| Entity | Needed for | On by default |
|---|---|---|
| `Metrics` | Battery and vehicle history, position, trips, charging sessions | No. **Enable it.** |
| `Events` | Exact distance, energy and temperatures on a trip | No. **Enable it.** |
| `Energy Transfer Log Entry` | Ford's own figures for each charging session | Yes |
| `etl` (entity ID ends in `_etl`) | Optional. Fills in past charges | No |

In Home Assistant, go to **Settings → Devices & Services → FordPass → 1 device**,
open the entity list, find `Metrics` and `Events`, and enable each one. It can
take a few minutes for the first values to appear. `States` and `Vehicles` are
not used by LightningROD and can stay disabled.

## Configuration

Go to **Settings > Home Assistant** to configure the connection.

| Field | Description |
|-------|-------------|
| HA URL | Full URL to your Home Assistant instance (e.g., `http://homeassistant.local:8123`) |
| Access Token | Long-lived access token (displayed masked after saving) |

After saving, LightningROD connects to Home Assistant, authenticates, and starts receiving events.

### VIN Auto-Detection

LightningROD automatically detects your vehicle's VIN by looking for FordPass entity IDs that match `sensor.fordpass_{vin}_*`. The detected VIN appears in the connection status area.

### Unit System

LightningROD reads Home Assistant's own unit setting; there is nothing to configure. Values are stored in metric and converted back for display.

### Event archive

Trips are worked out from the archived Metrics events, so the event archive must stay on (it is on by default). The status card shows a warning when it is off.

## Connection Status

The status section below the configuration form shows live connection information and updates every 10 seconds:

| Metric | Description |
|--------|-------------|
| Status badge | Connected, Connecting, Reconnecting, or Disconnected |
| Events Processed | Total sensor events received since last connect |
| Last Event | Timestamp of the most recent event |
| Errors | Count of processing errors |
| Last Successful Write | Timestamp of the last database write |
| Detected VIN | Auto-extracted vehicle identification |
| HA Unit System | Detected length and temperature units |

### Controls

- **Reconnect** -- Disconnect and reconnect
- **Disconnect** -- Stop the connection
- **Backfill History** -- Fetch historical charging sessions and gas price readings from Home Assistant's recorder

## How It Works

### Real-Time Data Flow

1. LightningROD opens a persistent WebSocket connection to Home Assistant
2. On connect, it fetches a full snapshot of all entities
3. It subscribes to `state_changed` events for ongoing updates
4. Incoming events from the Metrics, Events and Energy Transfer Log Entry sensors are read and stored

### Reconnection

If the connection drops, LightningROD reconnects automatically with increasing delays up to 60 seconds. When it reconnects, it fetches a fresh snapshot to fill any gaps.

If authentication fails, reconnection stops until you update the token in settings.

### Home Location Auto-Populate

On every successful connect, LightningROD pulls the `home` zone coordinates and name from Home Assistant and writes them into your app settings (`home_latitude`, `home_longitude`, `home_location_name`). If you already set home manually, it is left alone. These values help tag sessions that happened at home.

### Charging Session Detection

A charging session is recorded in two steps, the same way for Home Assistant and FordConnect:

1. **Detected from the vehicle's own readings.** When the `Metrics` sensor reports the plug disconnected after a charge, LightningROD works out the session from the readings taken while it was plugged in: start and end, state of charge, energy added to the battery, power and position. This needs the event archive, which is on by default.
2. **Refined from Ford's charge log.** A few minutes later `Energy Transfer Log Entry` reports Ford's own record of that charge. Its values replace the worked-out ones on the same session, and it adds what the readings do not carry, such as the street address.

If Ford never logs the charge, the session from step 1 stays. If LightningROD was not running during the charge, the session is created from the log alone.

Ford's log entry includes:

- Energy delivered (kWh)
- SOC at start and end
- Charge duration and plug-in duration
- Power stats (min, max, weighted average kW)
- Location with address, coordinates, and network name
- Charger type (AC Level 1, AC Level 2, DC Fast)

Sessions created from Home Assistant are tagged with a **HASS** data source badge on the sessions page.

Duplicate detection keeps the same session from being recorded twice. A charge reported by both Home Assistant and FordConnect is one session when the times overlap. Sessions you entered or imported are matched on start time and energy delivered.

### Charge History (optional)

ha-fordpass 2026.12 and later can expose Ford's log of your recent charges, not only the last one. The sensor's entity ID ends in `_etl` and it is **disabled by default**. Enable it in Home Assistant and LightningROD reads it with no further setup. The **Connection Status** card shows how many charges it holds.

- It holds the last 20 charges when Home Assistant starts, and up to 50 as new ones are added.
- Charges LightningROD does not have yet are added as sessions. This covers charges from before it was connected and any it missed while offline.
- Charges it already has are left as they are. Only blank fields are filled in, and anything you edited is kept.
- Each charge it lists gets Ford's own ID stored on the session (shown as **Ford log ID** in the session drawer). A charge with an ID is recognised by it from then on.
- Everything else works as before. Sessions are still created from `Energy Transfer Log Entry` whether or not this sensor is on.

If Home Assistant is set to miles, distance added is not read from this sensor, because ha-fordpass does not report it reliably there. Sessions recorded live still have it.

### Vehicle Telemetry

In addition to charging sessions, LightningROD ingests 29 FordPass sensors covering:

- **Vehicle status** -- Odometer, speed, ignition, gear position, brake status, temperatures, acceleration, deep sleep, connectivity
- **Battery** -- High-voltage SOC, range, 12V battery level, last energy consumed
- **Charging state** -- Plug status, charging status with station details
- **Tire pressure** -- All four wheels plus system state
- **GPS** -- Latitude and longitude (logged, not persisted)

Vehicle and battery telemetry is batched so multiple sensor updates are written as one database record.

## History Backfill

Click **Backfill History** to fetch historical states from Home Assistant's REST API. It pulls as much history as your recorder retains. It covers:

- `energytransferlogentry` — creates charging session records for charges before LightningROD was connected
- Configured **Gas Price Sensors** (station and/or average) — ingested into the gas price history used on the Costs page

Duplicate detection also applies during backfill, so existing sessions and gas readings are skipped automatically.

Backfill covers charging and gas history; to fix or recover historical *trip* data, use the [Data Repair](data-repair.md) tab instead.

!!! tip "First-time setup"
    After you set up the connection for the first time, run the backfill to import your historical charging and gas price data. After that, new sessions and readings come in automatically.
