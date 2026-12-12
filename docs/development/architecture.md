# Architecture

How LightningROD is structured and the patterns used throughout the codebase.

## Overview

LightningROD is a server-rendered web application. The backend handles all data access, computation, and HTML rendering. The frontend uses HTMX for dynamic updates without full page reloads, DaisyUI for UI components, and Plotly for interactive charts.

```
Browser (HTMX + DaisyUI + Plotly)
    |
FastAPI (routes, templates)
    |
Query Layer (web/queries/)
    |
SQLAlchemy 2.0 async ORM
    |
PostgreSQL 16
```

## Project Structure

```
LightningROD/
├── config.py                # Application settings (reads .env)
├── docker-compose.yml       # Production stack (web + db) — invoked from repo root
├── docker/                  # All other docker artifacts
│   ├── Dockerfile           # Multi-stage build (Node CSS + Python app)
│   ├── docker-compose.dev.yml       # Dev override (exposes db port)
│   ├── docker-compose.test.yml      # Dedicated test postgres on 5433
│   ├── docker-compose.standalone.yml # Single-container SQLite deploy (pull/run)
│   └── entrypoint.sh                # Migrations + uvicorn startup
├── input.css                # Tailwind v4 + DaisyUI source styles
├── package.json             # Node deps (tailwindcss, daisyui)
│
├── db/
│   ├── engine.py            # Async SQLAlchemy engine + session factory
│   ├── models/              # ORM models (9 tables)
│   └── migrations/          # Alembic migration files
│
├── web/
│   ├── main.py              # FastAPI app factory
│   ├── dependencies.py      # Database session dependency
│   ├── routes/              # Route handlers
│   ├── queries/             # Data access layer
│   ├── services/            # Business logic (csv_parser, etc.)
│   ├── templates/           # Jinja2 templates with HTMX partials
│   └── static/              # Compiled CSS, vendor JS (HTMX, Plotly)
│
├── scripts/
│   └── seed.py              # CSV-to-PostgreSQL import
│
└── data/                    # CSV files for seeding (gitignored)
```

## Application Startup

The FastAPI app is created by the factory function in `web/main.py`. On startup:

1. The `lifespan` context manager initializes the database engine
2. Jinja2 templates are loaded from `web/templates/`
3. Static files are mounted from `web/static/`
4. Route modules are included from `web/routes/`

In Docker, `docker/entrypoint.sh` runs Alembic migrations before starting uvicorn.

## Request Flow

### Full Page Request

```
Browser                   FastAPI                    Query Layer              PostgreSQL
   |                         |                           |                       |
   |-- GET /sessions ------->|                           |                       |
   |                         |-- query_sessions() ------>|                       |
   |                         |                           |-- SELECT ... -------->|
   |                         |                           |<-- rows --------------|
   |                         |<-- (data, total, summary) |                       |
   |                         |                           |                       |
   |                         |-- render sessions/index.html                      |
   |<-- full HTML page ------|                           |                       |
```

### HTMX Partial Update

When filtering or sorting, HTMX sends a request with `HX-Request: true`. The route returns only the partial template:

```
Browser                   FastAPI
   |                         |
   |-- GET /sessions ------->|  (with HX-Request header)
   |   ?charge_type=DC       |
   |                         |-- render sessions/partials/table.html
   |<-- table HTML only -----|
   |                         |
   (HTMX swaps into page)
```

## Data Sources and the Pipeline

A data source translates one provider's payloads into LightningROD's own shapes. The shared pipeline stores them. The two never mix: nothing under `pipeline/` imports from `sources/` (a test enforces it).

```
web/services/
  pipeline/                 shared, knows no manufacturer
    observation.py          the shapes a source hands over
    context.py              what a parser is told about its runtime
    status.py               battery and vehicle rows
    location.py             GPS fixes
    trips.py                trips: dedup, merge, manual rows protected
    sessions.py             charging sessions: dedup, merge, location
    derive.py               a trip or a charge from a series of samples
  sources/
    base.py, registry.py    what every source provides; the list of sources
    diagnostics.py          the last value each runtime saw per mapped field
    ford/
      metrics.py            reads Ford's `metrics` format (shared by both)
      samples.py            Ford readings as pipeline samples and GPS fixes
      trips.py              a trip from the samples of one drive (shared by both)
      history.py            reads a source's raw archive back to the last boundary
      fcon/                 FordConnect: OAuth, polling, config
      ha_fordpass/          Home Assistant FordPass: entities, parser, adapter, config
    home_assistant/
      ha_gas_price/         not a vehicle, so not under a manufacturer
```

To add a manufacturer, create `sources/<maker>/` with one folder per way of connecting. Each source folder holds a config schema, a transport and a parser that returns observations, then gets one line in `registry.py`. Code two of the maker's sources share sits at the top of the maker's folder. Dedup, merging, location matching and the odometer check come from `pipeline/` unchanged.

## Home Assistant Ingestion Architecture

Three FordPass entities are read. Each carries a Ford payload that the ha-fordpass integration passes through unchanged:

| Entity | Carries | Becomes |
|---|---|---|
| `metrics` | Ford's raw metrics, each value with its own `updateTime` | battery and vehicle status rows, GPS fixes, trips, regen and coaching scores |
| `events` | Ford's trip record | exact distance, energy, times and temperatures on a trip already stored |
| `energytransferlogentry` | Ford's log of the last finished charge | charging sessions |

Every other FordPass entity repeats a value that `metrics` already holds. They are archived and not read.

```
HA WebSocket
    |
ingestion/ha_websocket.py      connection, reconnect, catch-up sweep
    |
ingestion/raw_archive.py       every FordPass event, stored verbatim, in its own commit
    |
ha_fordpass/parser.py          one state -> observations. No database, no clock, no module state
    |
ha_fordpass/adapter.py         process_event(): hands the observations to pipeline/
    |
pipeline/                      status, trips, sessions, location (shared with FordConnect)
```

Things that are true by construction:

- **Time comes from the payload.** A row's `recorded_at` is the newest `updateTime` among its own values, a trip ends at ignition-off, a session at the end of the charge. No writer reads the clock, so replaying an old event lands on the row it made the first time.
- **Trips are folded from `metrics`.** When an ignition-off reading arrives, the adapter reads the drive's `metrics` states back from the archive and folds them into one trip, exactly as FordConnect does from its own archive. Ford refreshes its trip record for only some drives, so the `events` record adds detail to a trip and never creates one. Turning the event archive off therefore turns Home Assistant trips off.
- **Nothing is held in memory.** Each runtime builds one `IngestContext` (source, config id, Home Assistant's unit system) and passes it to every parse. Two connections to the same vehicle cannot collide.
- **The adapter never raises into the socket loop.** A failed event is rolled back to a savepoint and logged with the last four characters of the device id.

### Units

Units are declared on the mapping row and never inferred. `web/services/units/` is four small files:

- `data_map.py`: `DataMapping`, one row per source field: its unit, its column, and two flags.
- `resolve.py`: `resolve_unit(mapping, ctx)`. A row flagged `ha_unit_system_converted` is read in Home Assistant's unit system (`ctx.unit_system`); every other row is read in its declared `source_unit`. One field is flagged today: `energytransferlogentry.plugDetails.totalDistanceAdded`.
- `to_metric.py`: the conversion table (`mi`, `mph`, `degF`, `Wh`, `W`; SI units pass through). An unknown unit raises `UnknownSourceUnit`.
- `families.py`: which unit each Home Assistant unit system uses for distance, speed and temperature.

`wh_autoscale` is the one judgement call: battery capacity arrives as Wh on some firmware and kWh on others, so the shared Ford parser treats a value of 1000 or more as Wh.

A value whose unit cannot be resolved is dropped, not guessed. `/admin/data-sources` shows it with a "no unit" badge next to the last value seen for every mapped field; those sightings live on each runtime (`health["last_seen"]`), not in a module.

## Key Patterns

### Query Layer Separation

Route handlers do not contain SQL or ORM queries. All data access goes through `web/queries/`:

```python
# Route handler -- HTTP concerns only
sessions, total, summary = await query_sessions(db, filters, page, per_page)
return templates.TemplateResponse("sessions/index.html", {
    "sessions": sessions,
    "total": total,
    "summary": summary,
})
```

```python
# Query function -- data access only
async def query_sessions(db, filters, page, per_page):
    query = select(EVChargingSession)
    # Apply filters...
    result = await db.execute(query)
    return sessions, total, summary
```

### HTMX Partial Rendering

Routes check for the `HX-Request` header to decide between full page and partial:

```python
if request.headers.get("HX-Request"):
    return templates.TemplateResponse("sessions/partials/table.html", context)
return templates.TemplateResponse("sessions/index.html", context)
```

### Settings as Key-Value Store

User preferences are stored in `app_settings` as key-value pairs:

```python
# Read multiple settings in one query
settings = await get_app_settings_dict(db, [
    "gas_price", "vehicle_mpg", "efficiency_unit", "user_timezone"
])

# Write with upsert semantics
await set_app_setting(db, "efficiency_unit", "eu")
```

### Cost Hierarchy

Session costs follow a cascade: location `cost_per_kwh` > network `cost_per_kwh` > no estimate. The `estimated_cost` field is stored on the session record.

## Template Structure

Each page has an `index.html` and a `partials/` subdirectory:

```
templates/
├── base.html                     # Master layout (sidebar + content area)
├── partials/
│   ├── modal_shell.html          # Shared modal component
│   ├── filter_bar.html           # Shared date-range filter bar
│   └── pagination.html           # Shared pagination component
├── sessions/
│   ├── index.html                # Full page
│   └── partials/
│       ├── table.html            # Session table (HTMX target)
│       ├── filters.html          # Session-specific filters
│       ├── drawer.html           # Session detail drawer
│       ├── modal.html            # Session edit modal (3 tabs)
│       └── add_form.html         # Add session form
├── settings/
│   ├── index.html                # Settings page (tabbed)
│   └── partials/
│       ├── network_management.html
│       ├── network_edit_modal.html
│       ├── location_rows.html
│       ├── stall_rows.html
│       ├── import_tab.html
│       ├── import_preview.html
│       ├── import_row.html
│       └── ...
├── dashboard/
│   └── index.html
├── costs/
│   ├── index.html
│   └── partials/
└── energy/
    ├── index.html
    └── partials/
```

The `base.html` template provides the dark-mode sidebar layout using DaisyUI's drawer component, loads HTMX and Plotly from vendored static files.

## UI Component Library

The app uses [DaisyUI v5](https://daisyui.com/) as a CSS-only component library on top of Tailwind CSS v4. Components used throughout:

- `btn`, `badge`, `card`, `table` -- Core layout
- `tabs`, `modal`, `drawer` -- Navigation and overlays
- `select`, `checkbox`, `input` -- Form controls
- `stats` -- Metric displays

DaisyUI is CSS-only (zero JavaScript), which means components work correctly after HTMX partial swaps without re-initialization.
