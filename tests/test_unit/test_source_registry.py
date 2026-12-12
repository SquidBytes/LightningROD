"""Registry lookup + Pydantic round-trip tests for the source registry."""

import importlib

import pytest
from pydantic import BaseModel, ValidationError

from web.services.sources.base import DataSource
from web.services.sources.ford.ha_fordpass.config import HAFordpassConfig
from web.services.sources.registry import REGISTRY

pytestmark = pytest.mark.unit


def test_registry_sources():
    assert [d.source_name for d in REGISTRY] == ["ha_fordpass", "ha_gas_price", "fcon"]


def test_registry_has_fcon():
    by_name = {d.source_name: d for d in REGISTRY}
    d = by_name["fcon"]
    assert d.setup_flow == "oauth"
    assert d.secret_fields == frozenset(
        {"client_secret", "access_token", "refresh_token", "id_token"}
    )
    assert "client_id" not in d.secret_fields


def test_registry_has_ha_fordpass():
    """Existing ha_fordpass source still present (regression-lock)."""
    by_name = {d.source_name: d for d in REGISTRY}
    assert "ha_fordpass" in by_name
    d = by_name["ha_fordpass"]
    assert isinstance(d, DataSource)
    assert d.display_name == "Home Assistant (FordPass)"
    assert d.adapter_module == "web.services.sources.ford.ha_fordpass.adapter"
    assert d.config_schema is HAFordpassConfig
    assert d.setup_flow == "ha_websocket"
    assert d.secret_fields == frozenset({"ha_token"})


def test_registry_has_ha_gas_price():
    """ha_gas_price source with static setup flow.

    `setup_flow="static"` reflects v1's app_settings-keyed config — there is
    no auth handshake to run; entity_ids live in app_settings keys.
    """
    by_name = {d.source_name: d for d in REGISTRY}
    assert "ha_gas_price" in by_name
    d = by_name["ha_gas_price"]
    assert isinstance(d, DataSource)
    assert d.display_name == "Home Assistant (Gas Price Sensors)"
    assert d.adapter_module == "web.services.sources.home_assistant.ha_gas_price.adapter"
    assert issubclass(d.config_schema, BaseModel)
    assert d.setup_flow == "static"
    assert d.secret_fields == frozenset()


def test_every_registered_adapter_module_publishes_a_data_map():
    for d in REGISTRY:
        module = importlib.import_module(d.adapter_module)
        assert isinstance(module.DATA_MAP, dict), d.source_name
        assert all(m.key for m in module.DATA_MAP.values())


def test_secret_fields_are_declared_config_keys():
    """Every declared secret names a real key on that source's config schema."""
    for d in REGISTRY:
        unknown = d.secret_fields - set(d.config_schema.model_fields)
        assert not unknown, f"{d.source_name} declares unknown secrets: {unknown}"


def test_ha_fordpass_config_validates():
    cfg = HAFordpassConfig.model_validate(
        {"ha_url": "http://homeassistant.local:8123/", "ha_token": "secret"}
    )
    assert cfg.ha_url == "http://homeassistant.local:8123"  # trailing slash stripped
    assert cfg.ha_token == "secret"


def test_ha_fordpass_config_rejects_empty():
    with pytest.raises(ValidationError):
        HAFordpassConfig.model_validate({"ha_url": "", "ha_token": "x"})
    with pytest.raises(ValidationError):
        HAFordpassConfig.model_validate({"ha_url": "http://x", "ha_token": ""})


def test_ha_fordpass_config_is_only_how_to_reach_home_assistant():
    """The device id comes from the entity id and the units from Home Assistant, never a setting."""
    assert set(HAFordpassConfig.model_fields) == {"ha_url", "ha_token"}


def test_ha_fordpass_config_round_trip():
    cfg = HAFordpassConfig.model_validate(
        {
            "ha_url": "http://x",
            "ha_token": "t",
            # Keys an older version stored are ignored.
            "ha_unit_system": "metric",
            "ha_auto_connect": False,
            "ha_vin_override": "x",
        }
    )
    assert HAFordpassConfig.model_validate(cfg.model_dump()) == cfg
