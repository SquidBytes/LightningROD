"""Battery and vehicle status rows, one per (device_id, recorded_at, source_system)."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from db.models.battery_status import EVBatteryStatus
from db.models.vehicle_status import EVVehicleStatus
from web.services.pipeline.observation import INGEST_SCHEMA_VERSION, Observation
from web.util.timestamps import utc

BATTERY = EVBatteryStatus.__tablename__
VEHICLE = EVVehicleStatus.__tablename__
_MODELS: dict[str, Any] = {BATTERY: EVBatteryStatus, VEHICLE: EVVehicleStatus}


# A reading further than this from an instant says nothing about it.
NEAREST_WINDOW = timedelta(minutes=30)


async def nearest_reading(
    db: AsyncSession, column: InstrumentedAttribute, device_id: str, at: datetime
) -> float | None:
    """The status column's value closest to `at`, from any source; None if none is near."""
    model = column.class_
    rows = (
        await db.execute(
            select(model.recorded_at, column).where(
                model.device_id == device_id,
                column.isnot(None),
                model.recorded_at >= at - NEAREST_WINDOW,
                model.recorded_at <= at + NEAREST_WINDOW,
            )
        )
    ).all()
    if not rows:
        return None
    # Picked in Python: epoch arithmetic in SQL differs between PostgreSQL and SQLite.
    return min(rows, key=lambda r: abs(utc(r[0]) - utc(at)))[1]


async def _clamp_odometer(
    db: AsyncSession, device_id: str, at: datetime, odometer: float
) -> float:
    """Never let the odometer run backwards past an earlier reading."""
    previous = await db.scalar(
        select(func.max(EVVehicleStatus.odometer)).where(
            EVVehicleStatus.device_id == device_id,
            EVVehicleStatus.recorded_at < at,
        )
    )
    return max(odometer, float(previous)) if previous is not None else odometer


async def upsert_status(db: AsyncSession, observations: Iterable[Observation]) -> int:
    """Insert each row, or set only the observed columns on the one already there."""
    count = 0
    for obs in observations:
        model = _MODELS[obs.table]
        values = dict(obs.values)
        if obs.table == VEHICLE and values.get("odometer") is not None:
            values["odometer"] = await _clamp_odometer(
                db, obs.device_id, obs.recorded_at, values["odometer"]
            )
        version = INGEST_SCHEMA_VERSION.get(obs.source_system)
        if version is not None and hasattr(model, "ingest_schema_version"):
            values["ingest_schema_version"] = version
        existing = await db.scalar(
            select(model).where(
                model.device_id == obs.device_id,
                model.recorded_at == obs.recorded_at,
                model.source_system == obs.source_system,
            )
        )
        if existing is None:
            db.add(
                model(
                    device_id=obs.device_id,
                    recorded_at=obs.recorded_at,
                    source_system=obs.source_system,
                    original_timestamp=obs.recorded_at,
                    **values,
                )
            )
        else:
            for column, value in values.items():
                setattr(existing, column, value)
        count += 1
    await db.flush()
    return count
