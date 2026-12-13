"""Synthetic Home Assistant fordpass states (no real identifiers)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from db.models.raw_event import HARawEvent
from tests.test_fcon.payloads import telemetry
from web.services.pipeline.context import IngestContext
from web.services.sources.ford.ha_fordpass import adapter

DEVICE = "yourvin0000000001"
METRIC = IngestContext("ha_fordpass", 1, {"length": "km", "temperature": "°C"})
IMPERIAL = IngestContext("ha_fordpass", 2, {"length": "mi", "temperature": "°F"})
ACTUAL = {
    "location": {"lat": 10.0, "lon": 20.0, "alt": 5.0},
    "gpsDimension": "DIM_3D",
    "gpsCoordinateMethod": "ACTUAL",
}


def entity_id(slug: str, device_id: str = DEVICE) -> str:
    return f"sensor.fordpass_{device_id}_{slug}"


def _state(state: Any, attributes: dict, at: datetime, *, sent: datetime | None = None) -> dict:
    """`at` is when the entity last changed; `sent` when Home Assistant delivered it."""
    return {
        "state": state,
        "attributes": attributes,
        "last_changed": at.isoformat(),
        "last_updated": (sent or at).isoformat(),
    }


def metrics_state(at: datetime, ignition: str, odometer: float, **values: Any) -> dict:
    """The metrics entity as Ford reported it at `at`: the dict FordConnect telemetry carries."""
    stamp = at.strftime("%Y-%m-%dT%H:%M:%SZ")
    metrics = telemetry(stamp, ignitionStatus=ignition, odometer=odometer, **values)["metrics"]
    return _state(len(metrics), metrics, at)


def events_state(
    key_off: datetime, *, sent: datetime | None = None, distance: float = 13.4,
    energy_wh: float = 2400, duration: float = 2470,
) -> dict:
    trip = {
        "distance_traveled": distance, "energy_consumed": energy_wh, "trip_duration": duration,
        "ambient_temperature": 23, "cabin_temperature": 21, "outside_air_ambient_temperature": 24,
    }
    record = {
        "updateTime": key_off.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "oemData": {"trip_data": {"stringArrayValue": [json.dumps(trip)]}},
    }
    return _state(1, {"customEvents": {"xev-key-off-trip-segment-data": record}}, key_off, sent=sent)


def charge_log_state(
    start: datetime, *, sent: datetime | None = None, energy: float = 30.0,
    distance_added: float = 103, hours: float = 2, **location: Any,
) -> dict:
    end = start + timedelta(hours=hours)
    attributes = {
        "energyConsumed": energy,
        "chargerType": "AC_BASIC",
        "timeStamp": (end + timedelta(minutes=1)).isoformat(),
        "energyTransferDuration": {
            "begin": start.isoformat(), "end": end.isoformat(), "totalTime": hours * 3600,
        },
        "plugDetails": {"totalPluggedInTime": hours * 3600 + 120, "totalDistanceAdded": distance_added},
        "stateOfCharge": {"firstSOC": 40, "lastSOC": 80},
        "power": {"max": 11000.0, "min": 600.0, "weightedAverage": 9000.0},
        "location": {"name": "Example Charger", "network": "UNKNOWN", **location},
        "friendly_name": "fordpass Energy Transfer Log Entry",
    }
    return _state(str(energy), attributes, end, sent=sent)


def charge_history_state(*logs: dict, sent: datetime | None = None) -> dict:
    """The etl entity holding these charge-log states' entries, newest first, with Ford's ids."""
    entries = [
        {"id": f"entry-{n}", "deviceId": DEVICE,
         **{k: v for k, v in log["attributes"].items() if k != "friendly_name"}}
        for n, log in enumerate(logs)
    ]
    at = datetime.fromisoformat(logs[0]["last_changed"])
    return _state(len(entries), {"etl": entries, "friendly_name": "fordpass etl"}, at, sent=sent)


async def deliver(
    db: AsyncSession, slug: str, state: dict, ctx: IngestContext = METRIC, device_id: str = DEVICE,
):
    """Archive a state, then ingest it: the order the transport keeps."""
    db.add(HARawEvent(
        entity_id=entity_id(slug, device_id), device_id=device_id, slug=slug, state=str(state["state"]),
        payload=state, ha_unit_system=ctx.unit_system,
        recorded_at=datetime.fromisoformat(state["last_updated"]),
        config_id=ctx.config_id, source_system=ctx.source_system,
    ))
    await db.flush()
    return await adapter.ingest_event(entity_id(slug, device_id), state, ctx, db)
