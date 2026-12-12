"""Base types every source package builds on.

A source is a package under `web/services/sources/<maker>/<source_name>/`
that declares its own `DATA_SOURCE`. Its adapter module publishes `DATA_MAP`
and an entry point shaped by its transport: an entity id and a state for a
Home Assistant source, an endpoint name and a response body for a polling
one. Each takes an `IngestContext` and hands observations to `pipeline/`.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol

from pydantic import BaseModel

from web.services.units.data_map import DataMapping

if TYPE_CHECKING:
    from db.models.data_source_config import DataSourceConfig
    from web.services.ingestion.base import IngestionRuntime

# (config row, decrypted config_json) -> runtime. The row's own config_json
# still holds ciphertext; builders read the second argument.
RuntimeBuilder = Callable[["DataSourceConfig", dict], "IngestionRuntime"]


class SourceAdapter(Protocol):
    """What the registry reads off an adapter module."""

    # (source pattern, source field) -> how that field becomes a column.
    DATA_MAP: dict[tuple[str, str], DataMapping]


@dataclass(frozen=True)
class DataSource:
    """One shipped source: its config schema, adapter module and setup flow.

    `secret_fields` are the config_json keys encrypted at rest. `build_runtime`
    is None for a source with no transport of its own.
    """

    source_name: str
    display_name: str
    adapter_module: str
    config_schema: type[BaseModel]
    setup_flow: Literal["ha_websocket", "oauth", "static", "none"]
    secret_fields: frozenset[str] = frozenset()
    build_runtime: RuntimeBuilder | None = None
