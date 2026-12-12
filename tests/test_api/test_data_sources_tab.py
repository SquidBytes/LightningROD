"""Integration tests for Settings Data Sources tab + per-source POST handler."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from db.models.data_source_config import DataSourceConfig
from web.routes import settings as settings_routes
from web.routes.settings import _mask_token
from web.services.secrets import is_encrypted
from web.services.sources.config_secrets import open_config
from web.services.sources.config_store import find_row


def _stored_token(row: DataSourceConfig) -> str:
    """The row's token must be ciphertext; return what it decrypts to."""
    assert is_encrypted(row.config_json["ha_token"])
    return open_config("ha_fordpass", row.config_json).values["ha_token"]

pytestmark = pytest.mark.db


async def _seed_default(db_session, *, ha_url: str, ha_token: str, **extra):
    """Update the migration-seeded ha_fordpass:default row to known values."""
    result = await db_session.execute(
        select(DataSourceConfig).where(
            DataSourceConfig.source_name == "ha_fordpass",
            DataSourceConfig.instance_label == "default",
        )
    )
    row = result.scalar_one_or_none()
    if row is None:
        row = DataSourceConfig(
            source_name="ha_fordpass",
            instance_label="default",
            config_json={},
            enabled=True,
        )
        db_session.add(row)
    row.config_json = {"ha_url": ha_url, "ha_token": ha_token, **extra}
    await db_session.commit()
    return row


async def test_get_data_sources_tab_renders_one_card(client, db_session):
    """GET /settings/data-sources renders the unified Home Assistant card.

    ha_fordpass + ha_gas_price are consolidated into a single card with
    "FordPass" and "Gas Price Sensors" sub-sections.
    """
    await _seed_default(
        db_session,
        ha_url="http://homeassistant.local:8123",
        ha_token="abcdefgh12345678",
    )

    response = await client.get("/settings/data-sources")
    assert response.status_code == 200
    body = response.text
    assert "Home Assistant" in body
    # Settings that did nothing are gone from the form.
    assert "ha_unit_system" not in body and "ha_auto_connect" not in body
    assert ">Gas Price Sensors<" in body
    assert "http://homeassistant.local:8123" in body
    # Masked token: last 8 chars visible, prior chars asterisks
    assert "********12345678" in body or "***12345678" in body
    # Token must NOT appear in plaintext in the rendered HTML
    assert "abcdefgh12345678" not in body


async def test_card_has_no_vin_override_input(client, db_session):
    """The device id comes from the entity id, never from a setting."""
    await _seed_default(db_session, ha_url="http://x", ha_token="abcdefgh12345678")

    response = await client.get("/settings/data-sources")

    assert 'name="ha_url"' in response.text
    assert "ha_vin_override" not in response.text


async def test_post_ignores_a_vin_override_from_an_old_form(client, db_session):
    response = await client.post(
        "/settings/data-sources/ha_fordpass",
        data={"ha_url": "http://x", "ha_token": "sometoken12345678", "ha_vin_override": "YOUR_VIN"},
    )

    assert response.status_code == 200
    row = await find_row(db_session, "ha_fordpass")
    await db_session.refresh(row)
    assert "ha_vin_override" not in row.config_json


@pytest.mark.parametrize(
    ("health", "text"),
    [
        (lambda now: {"connection_state": "connected", "last_successful_write": None}, "no events yet"),
        (
            lambda now: {
                "connection_state": "connected",
                "last_successful_write": (now - timedelta(minutes=5, seconds=30)).isoformat(),
            },
            "last event 5 min ago",
        ),
    ],
)
async def test_card_last_event_text_is_the_runtimes_last_successful_write(
    client, db_session, monkeypatch, health, text
):
    await _seed_default(db_session, ha_url="http://x", ha_token="abcdefgh12345678")
    runtime = SimpleNamespace(health=health(datetime.now(UTC)))
    monkeypatch.setattr(settings_routes.supervisor, "get_runtime", lambda *_: runtime)

    response = await client.get("/settings/data-sources")

    assert text in response.text


async def test_card_with_no_runtime_shows_no_events_yet(client, db_session, monkeypatch):
    await _seed_default(db_session, ha_url="http://x", ha_token="abcdefgh12345678")
    monkeypatch.setattr(settings_routes.supervisor, "get_runtime", lambda *_: None)

    response = await client.get("/settings/data-sources")

    assert "no events yet" in response.text
    assert ">disconnected</span>" in response.text


async def test_post_data_source_without_key_stores_plain_token(client, db_session, no_secret_key):
    """No LR_SECRET_KEY: the token is stored exactly as entered, as before."""
    response = await client.post(
        "/settings/data-sources/ha_fordpass",
        data={
            "ha_url": "http://homeassistant.local:8123",
            "ha_token": "plaintoken12345678",
            "ha_unit_system": "auto",
            "ha_auto_connect": "true",
        },
    )
    assert response.status_code == 200
    row = await find_row(db_session, "ha_fordpass")
    await db_session.refresh(row)
    assert row.config_json["ha_token"] == "plaintoken12345678"


async def test_post_data_source_saves_real_token(client, db_session):
    """Key set: a real (non-masked) token is persisted as ciphertext."""
    response = await client.post(
        "/settings/data-sources/ha_fordpass",
        data={
            "ha_url": "http://homeassistant.local:8123",
            "ha_token": "newrealtoken9999",
            "ha_unit_system": "metric",
            "ha_auto_connect": "true",
        },
    )
    assert response.status_code == 200
    result = await db_session.execute(
        select(DataSourceConfig).where(
            DataSourceConfig.source_name == "ha_fordpass",
            DataSourceConfig.instance_label == "default",
        )
    )
    row = result.scalar_one()
    await db_session.refresh(row)
    assert _stored_token(row) == "newrealtoken9999"
    assert row.config_json["ha_url"] == "http://homeassistant.local:8123"
    # A stale form's extra fields are not stored.
    assert "ha_unit_system" not in row.config_json


async def test_post_data_source_masked_token_preserves_existing(client, db_session):
    """POST with a masked-token placeholder must NOT overwrite the stored token."""
    original_token = "originaltoken1234"
    row = await _seed_default(
        db_session,
        ha_url="http://x",
        ha_token=original_token,
    )

    response = await client.post(
        "/settings/data-sources/ha_fordpass",
        data={
            "ha_url": "http://x",
            "ha_token": _mask_token(original_token),
            "ha_unit_system": "auto",
            "ha_auto_connect": "true",
        },
    )
    assert response.status_code == 200
    await db_session.refresh(row)
    assert _stored_token(row) == original_token


async def test_post_data_source_validation_error(client, db_session):
    """Empty ha_url violates min_length=1 and returns 422 with field name surfaced."""
    response = await client.post(
        "/settings/data-sources/ha_fordpass",
        data={
            "ha_url": "",
            "ha_token": "x",
            "ha_unit_system": "auto",
        },
    )
    assert response.status_code == 422
    assert "ha_url" in response.text


async def test_post_data_source_inserts_row_on_fresh_install(client, db_session):
    """Fresh install: no seed row exists, first save INSERTs one.

    The default row is only seeded when legacy app_settings ha_url/ha_token
    exist to copy from.
    """
    from sqlalchemy import delete

    await db_session.execute(
        delete(DataSourceConfig).where(
            DataSourceConfig.source_name == "ha_fordpass",
            DataSourceConfig.instance_label == "default",
        )
    )
    await db_session.commit()

    response = await client.post(
        "/settings/data-sources/ha_fordpass",
        data={
            "ha_url": "http://homeassistant.local:8123",
            "ha_token": "freshinstalltoken",
            "ha_unit_system": "auto",
            "ha_auto_connect": "true",
        },
    )
    assert response.status_code == 200

    result = await db_session.execute(
        select(DataSourceConfig).where(
            DataSourceConfig.source_name == "ha_fordpass",
            DataSourceConfig.instance_label == "default",
        )
    )
    row = result.scalar_one()
    assert _stored_token(row) == "freshinstalltoken"
    assert row.config_json["ha_url"] == "http://homeassistant.local:8123"
    assert row.enabled is True


async def test_post_unknown_source_404(client):
    """POST to an unregistered source_name returns 404."""
    response = await client.post(
        "/settings/data-sources/bogus",
        data={"ha_url": "x", "ha_token": "y"},
    )
    assert response.status_code == 404


async def test_settings_index_no_longer_has_hass_tab(client):
    """Settings index renders without the old Home Assistant tab or /settings/hass refs."""
    response = await client.get("/settings")
    assert response.status_code == 200
    body = response.text
    assert 'aria-label="Data Sources"' in body
    assert 'aria-label="Home Assistant"' not in body
    assert "/settings/hass" not in body


async def test_masked_resave_of_encrypted_token_keeps_ciphertext(client, db_session):
    """A settings round-trip must never write plaintext back over ciphertext."""
    from web.services.sources.config_secrets import seal_config

    row = await _seed_default(db_session, ha_url="http://x", ha_token="placeholder")
    row.config_json = seal_config(
        "ha_fordpass", {"ha_url": "http://x", "ha_token": "sealedtoken12345678"}
    )
    await db_session.commit()

    page = await client.get("/settings/data-sources")
    assert "sealedtoken12345678" not in page.text
    assert "enc:v1:" not in page.text

    response = await client.post(
        "/settings/data-sources/ha_fordpass",
        data={
            "ha_url": "http://x",
            "ha_token": _mask_token("sealedtoken12345678"),
            "ha_unit_system": "auto",
            "ha_auto_connect": "true",
        },
    )
    assert response.status_code == 200
    await db_session.refresh(row)
    assert _stored_token(row) == "sealedtoken12345678"


async def test_unreadable_token_asks_for_reentry(client, db_session):
    """Ciphertext from another key renders a re-entry warning, never a crash."""
    from web.services.secrets import SecretBox

    foreign = SecretBox("some-other-key").encrypt("lostforever1234")
    await _seed_default(db_session, ha_url="http://kept.example", ha_token=foreign)

    response = await client.get("/settings/data-sources")
    assert response.status_code == 200
    assert "encryption key is missing or changed" in response.text
    assert "http://kept.example" in response.text
