"""Admin: Data Sources diagnostic page.

Lets the user trace any displayed value back to source entity -> field ->
unit -> the value last seen. The last-seen values come from each running
runtime's `health`; a source with no runtime shows its mappings alone.

Ungated because the app is single-user; multi-user would add a guard here.
"""
from __future__ import annotations

import importlib
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from web.dependencies import DbSession
from web.queries.vehicles import get_active_vehicle, get_all_vehicles
from web.services.ingestion import supervisor
from web.services.sources.registry import REGISTRY
from web.services.units.data_map import DataMapping

router = APIRouter(prefix="/admin")
templates = Jinja2Templates(directory="web/templates")


def _last_seen(runtimes: list[dict[str, Any]], source_name: str) -> dict[str, dict[str, Any]]:
    """DataMapping.key -> newest sighting across every runtime of one source."""
    newest: dict[str, dict[str, Any]] = {}
    for runtime in runtimes:
        if runtime.get("source_name") != source_name:
            continue
        for key, seen in (runtime.get("last_seen") or {}).items():
            if key not in newest or seen["seen_at"] > newest[key]["seen_at"]:
                newest[key] = seen
    return newest


def _load_groups(runtimes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`[{"source_name", "rows": [{"mapping", "last_seen"}]}]`, read at request time."""
    out: list[dict[str, Any]] = []
    for source in REGISTRY:
        module = importlib.import_module(source.adapter_module)
        mappings: list[DataMapping] = list(getattr(module, "DATA_MAP", {}).values())
        last_seen = _last_seen(runtimes, source.source_name)
        out.append(
            {
                "source_name": source.source_name,
                "rows": [
                    {"mapping": m, "last_seen": last_seen.get(m.key)}
                    for m in sorted(
                        mappings, key=lambda m: (m.source.kind, m.source.pattern, m.source_field)
                    )
                ],
            }
        )
    out.sort(key=lambda g: g["source_name"])
    return out


@router.get("/data-sources", response_class=HTMLResponse)
async def data_sources_page(
    request: Request,
    db: DbSession,
):
    active_vehicle = await get_active_vehicle(db)
    all_vehicles = await get_all_vehicles(db)
    runtimes = supervisor.health()
    return templates.TemplateResponse(
        request,
        "admin/data_sources.html",
        {
            "active_page": "data_sources",
            "active_vehicle": active_vehicle,
            "all_vehicles": all_vehicles,
            "groups": _load_groups(runtimes),
            "runtimes": runtimes,
        },
    )
