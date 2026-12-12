"""GET /admin/data-sources: every mapping, and the last value each runtime saw for it."""

import pytest
from httpx import AsyncClient

import web.developer_mode as developer_mode
from web.routes.admin import data_sources
from web.services.sources.ford.ha_fordpass.adapter import DATA_MAP

pytestmark = [pytest.mark.db]

URL = "/admin/data-sources"
DISTANCE_ADDED = DATA_MAP[
    ("sensor.fordpass_{vin}_energytransferlogentry", "plugDetails.totalDistanceAdded")
]


def _runtime(last_seen: dict) -> dict:
    return {
        "source_name": "ha_fordpass",
        "instance_label": "default",
        "connection_state": "connected",
        "events_processed": 1,
        "errors": 0,
        "last_event_at": None,
        "last_seen": last_seen,
    }


@pytest.fixture
def runtimes(monkeypatch):
    """What the supervisor reports; empty until a test fills it."""
    reported: list[dict] = []
    monkeypatch.setattr(data_sources.supervisor, "health", lambda: reported)
    return reported


async def test_page_lists_each_registered_source(client: AsyncClient, runtimes):
    r = await client.get(URL)

    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    for source_name in ("ha_fordpass", "fcon", "ha_gas_price"):
        assert f">{source_name}</h2>" in r.text


async def test_page_has_the_mapping_table_columns(client: AsyncClient, runtimes):
    r = await client.get(URL)

    for header in (
        "Source Entity", "Source Attribute", "Declared Unit", "DB Table", "DB Column",
        "Target Unit", "Last Value", "Stored As", "Last Seen (UTC)", "Notes",
    ):
        assert f"<th>{header}</th>" in r.text, header


async def test_page_shows_every_mapping(client: AsyncClient, runtimes):
    r = await client.get(URL)

    for mapping in DATA_MAP.values():
        assert f">{mapping.source_field}</code>" in r.text, mapping.source_field
        assert f">{mapping.db_column}</code>" in r.text, mapping.db_column


async def test_only_the_localized_field_is_marked_as_in_home_assistant_units(
    client: AsyncClient, runtimes
):
    r = await client.get(URL)

    localized = [m.source_field for m in DATA_MAP.values() if m.ha_unit_system_converted]
    assert localized == ["plugDetails.totalDistanceAdded"]
    # Once in the legend and once on the row.
    assert r.text.count(">HA units</span>") == 2


async def test_no_runtime_has_seen_anything_yet(client: AsyncClient, runtimes):
    r = await client.get(URL)

    assert r.status_code == 200
    assert "No runtimes spawned" in r.text
    assert "never observed" in r.text


async def test_a_runtime_that_has_seen_no_events_still_renders(client: AsyncClient, runtimes):
    runtimes.append(_runtime({}))

    r = await client.get(URL)

    assert r.status_code == 200
    assert "No runtimes spawned" not in r.text
    assert "never observed" in r.text


async def test_a_sighting_shows_the_value_its_unit_what_was_stored_and_when(
    client: AsyncClient, runtimes
):
    runtimes.append(_runtime({
        DISTANCE_ADDED.key: {
            "value": 64, "unit": "mi", "converted": 103.0, "seen_at": "2026-01-01T00:00:00+00:00",
        },
    }))

    r = await client.get(URL)

    assert '<code class="text-xs">64</code>' in r.text
    assert '<span class="text-base-content/50 text-xs">mi</span>' in r.text
    assert '<code class="text-xs">103.0</code>' in r.text
    assert "2026-01-01T00:00:00+00:00" in r.text
    # Only in the legend.
    assert r.text.count(">no unit</span>") == 1


async def test_a_value_seen_with_no_unit_is_shown_with_a_no_unit_badge(
    client: AsyncClient, runtimes
):
    runtimes.append(_runtime({
        DISTANCE_ADDED.key: {
            "value": 64, "unit": None, "converted": None, "seen_at": "2026-01-01T00:00:00+00:00",
        },
    }))

    r = await client.get(URL)

    assert '<code class="text-xs">64</code>' in r.text
    # In the legend and on the row.
    assert r.text.count(">no unit</span>") == 2
    assert '<code class="text-xs">103.0</code>' not in r.text


async def test_the_newest_sighting_across_a_sources_runtimes_is_shown(
    client: AsyncClient, runtimes
):
    for value, seen_at in ((64, "2026-01-01T00:00:00+00:00"), (71, "2026-01-02T00:00:00+00:00")):
        runtimes.append(_runtime({
            DISTANCE_ADDED.key: {"value": value, "unit": "mi", "converted": 1.0, "seen_at": seen_at},
        }))

    r = await client.get(URL)

    assert '<code class="text-xs">71</code>' in r.text
    assert '<code class="text-xs">64</code>' not in r.text


async def test_another_sources_sighting_is_not_shown_on_this_sources_rows(
    client: AsyncClient, runtimes
):
    runtimes.append({**_runtime({
        DISTANCE_ADDED.key: {
            "value": 64, "unit": "mi", "converted": 103.0, "seen_at": "2026-01-01T00:00:00+00:00",
        },
    }), "source_name": "fcon"})

    r = await client.get(URL)

    assert '<code class="text-xs">64</code>' not in r.text


@pytest.mark.parametrize("enabled", [True, False])
async def test_sidebar_link_follows_developer_mode(client: AsyncClient, runtimes, enabled):
    developer_mode.set_enabled(enabled)
    try:
        r = await client.get(URL)
    finally:
        developer_mode.set_enabled(False)

    assert ('href="/admin/data-sources"' in r.text) is enabled
