"""HAWebSocketRuntime._dispatch: archive first, then gas price, then the fordpass adapter."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch

import pytest

from tests.conftest import FixedSessionFactory
from tests.test_ha_fordpass.states import entity_id, metrics_state
from web.services.ingestion.ha_websocket import HAWebSocketRuntime
from web.services.pipeline.observation import Observation

pytestmark = pytest.mark.unit

GAS = "web.services.sources.home_assistant.ha_gas_price.adapter.try_handle_event"
FORDPASS = "web.services.sources.ford.ha_fordpass.adapter.process_event"
RANGE = "ha_entity_id|sensor.fordpass_{vin}_metrics|xevBatteryRange"
AT = datetime(2026, 11, 7, 10, 0, tzinfo=UTC)

# What the adapter hands back for a state that wrote one battery row.
WROTE = [
    Observation(
        "TESTVIN0000001234", "ev_battery_status", AT, {"hv_battery_range": 260}, "ha_fordpass",
        raw={"xevBatteryRange": {"updateTime": "2026-11-07T10:00:00Z", "value": 260}},
    )
]
# What it hands back for a state it does not read, or that held nothing.
NOTHING: list = []


@pytest.fixture
def archive_store():
    """Stub the archive writer — the real one would issue an INSERT."""
    with patch(
        "web.services.ingestion.raw_archive.raw_archive.store", new=AsyncMock()
    ) as store_mock:
        yield store_mock


def _runtime(config_id: int = 1) -> HAWebSocketRuntime:
    return HAWebSocketRuntime(config_id=config_id, ha_url="http://x", ha_token="t")


def _branches(gas: bool | Exception = False, fordpass: list | None = NOTHING):
    """Patches for both typed branches: `gas` is returned or raised, `fordpass` returned."""
    gas_mock = (
        AsyncMock(side_effect=gas) if isinstance(gas, Exception) else AsyncMock(return_value=gas)
    )
    return patch(GAS, new=gas_mock), patch(FORDPASS, new=AsyncMock(return_value=fordpass))


async def test_a_gas_price_event_never_reaches_the_fordpass_adapter(archive_store):
    gas, fordpass = _branches(gas=True)
    with gas as gas_mock, fordpass as fordpass_mock:
        await _runtime()._dispatch("sensor.gas_price_station", {"state": "3.50"})

    gas_mock.assert_awaited_once()
    fordpass_mock.assert_not_awaited()


async def test_any_other_event_goes_to_the_fordpass_adapter_with_the_runtimes_context(archive_store):
    state = {"state": "85"}
    gas, fordpass = _branches()
    with gas as gas_mock, fordpass as fordpass_mock:
        await _runtime(42)._dispatch("sensor.fordpass_VIN_metrics", state)

    gas_mock.assert_awaited_once()
    fordpass_mock.assert_awaited_once()
    event_entity, new_state, ctx, _db = fordpass_mock.call_args.args
    assert (event_entity, new_state) == ("sensor.fordpass_VIN_metrics", state)
    assert (ctx.source_system, ctx.config_id) == ("ha_fordpass", 42)


async def test_a_gas_branch_error_does_not_lose_the_event(archive_store, caplog):
    gas, fordpass = _branches(gas=RuntimeError("kaboom"), fordpass=WROTE)
    with gas, fordpass as fordpass_mock, caplog.at_level("INFO", logger="lightningrod.hass"):
        await _runtime()._dispatch("sensor.fordpass_VIN_metrics", {"state": "1"})

    fordpass_mock.assert_awaited_once()
    assert "branch=fordpass raised=True" in caplog.text


async def test_every_event_is_archived_under_the_runtimes_config_id(archive_store):
    gas, fordpass = _branches()
    with gas, fordpass:
        await _runtime(7)._dispatch("sensor.fordpass_VIN_soc", {"state": "85"})

    archive_store.assert_awaited_once()
    args, kwargs = archive_store.call_args
    assert args[0] == "sensor.fordpass_VIN_soc"
    assert kwargs.get("config_id") == 7


async def test_the_archive_is_written_before_either_typed_branch(archive_store):
    """The raw write happens before any typed branch can roll its session back."""
    calls: list[str] = []
    archive_store.side_effect = lambda *a, **k: calls.append("archive")

    with (
        patch(GAS, new=AsyncMock(side_effect=lambda *a, **k: calls.append("gas") or False)),
        patch(FORDPASS, new=AsyncMock(side_effect=lambda *a, **k: calls.append("fordpass") or [])),
    ):
        await _runtime()._dispatch("sensor.fordpass_VIN_soc", {"state": "85"})

    assert calls == ["archive", "gas", "fordpass"]


async def test_an_archive_that_raises_does_not_stop_the_typed_branches(archive_store):
    """An exception escaping here would halt every write for every event that follows."""
    archive_store.side_effect = RuntimeError("archive exploded")
    gas, fordpass = _branches()
    with gas as gas_mock, fordpass as fordpass_mock:
        await _runtime()._dispatch("sensor.fordpass_VIN_soc", {"state": "85"})

    gas_mock.assert_awaited_once()
    fordpass_mock.assert_awaited_once()


async def test_a_failing_archive_write_does_not_stop_the_typed_branches():
    """The real writer, against a session factory that refuses to open."""
    def _no_connection():
        raise RuntimeError("pool exhausted")

    gas, fordpass = _branches()
    with (
        patch("web.services.ingestion.raw_archive.AsyncSessionLocal", new=_no_connection),
        gas as gas_mock,
        fordpass as fordpass_mock,
    ):
        await _runtime()._dispatch("sensor.fordpass_VIN_soc", {"state": "85"})

    gas_mock.assert_awaited_once()
    fordpass_mock.assert_awaited_once()


# --- the per-event log line -------------------------------------------------------


async def test_an_event_that_wrote_rows_logs_one_line_with_the_device_suffix_only(
    archive_store, caplog
):
    gas, fordpass = _branches(fordpass=WROTE)
    with gas, fordpass, caplog.at_level("INFO", logger="lightningrod.hass"):
        await _runtime()._dispatch(
            "sensor.fordpass_TESTVIN0000001234_metrics",
            {"state": "85", "last_updated": "2026-11-07T10:00:00+00:00"},
        )

    (line,) = [r.getMessage() for r in caplog.records if r.getMessage().startswith("event ")]
    assert line == (
        "event slug=metrics device=1234 last_updated=2026-11-07T10:00:00+00:00 "
        "branch=fordpass raised=False"
    )


async def test_a_vehicle_entity_that_is_not_read_logs_branch_none(archive_store, caplog):
    gas, fordpass = _branches()
    with gas, fordpass, caplog.at_level("INFO", logger="lightningrod.hass"):
        await _runtime()._dispatch("sensor.fordpass_TESTVIN0000001234_soc", {"state": "85"})

    assert "event slug=soc device=1234 last_updated=None branch=none raised=False" in caplog.text


async def test_a_gas_price_event_logs_the_gas_branch(archive_store, caplog):
    gas, fordpass = _branches(gas=True)
    with gas, fordpass, caplog.at_level("INFO", logger="lightningrod.hass"):
        await _runtime()._dispatch("sensor.gas_price_station", {"state": "3.50"})

    assert "slug=sensor device=- last_updated=None branch=gas raised=False" in caplog.text


async def test_an_event_the_adapter_failed_on_logs_raised(archive_store, caplog):
    """The adapter never raises: None means it failed and undid its writes."""
    gas, fordpass = _branches(fordpass=None)
    with gas, fordpass, caplog.at_level("INFO", logger="lightningrod.hass"):
        await _runtime()._dispatch("sensor.fordpass_TESTVIN0000001234_metrics", {"state": "1"})

    assert "slug=metrics device=1234 last_updated=None branch=none raised=True" in caplog.text


async def test_an_entity_nobody_handles_is_logged_at_debug_only(archive_store, caplog):
    gas, fordpass = _branches()
    with gas, fordpass, caplog.at_level("DEBUG", logger="lightningrod.hass"):
        await _runtime()._dispatch("light.kitchen", {"state": "on"})

    (record,) = [r for r in caplog.records if r.getMessage().startswith("event ")]
    assert record.levelname == "DEBUG"
    assert "slug=light device=- last_updated=None branch=none raised=False" in record.getMessage()


# --- health ------------------------------------------------------------------------


async def test_health_is_untouched_by_an_event_that_wrote_nothing(archive_store):
    runtime = _runtime()

    for result in (NOTHING, None):
        gas, fordpass = _branches(fordpass=result)
        with gas, fordpass:
            await runtime._dispatch("sensor.fordpass_VIN_metrics", {"state": "1"})

    assert runtime.health["last_successful_write"] is None
    assert runtime.health["last_seen"] == {}


async def test_health_records_the_write_and_the_values_last_seen(archive_store):
    runtime = _runtime()
    before = datetime.now(UTC)

    gas, fordpass = _branches(fordpass=WROTE)
    with gas, fordpass:
        await runtime._dispatch("sensor.fordpass_TESTVIN0000001234_metrics", {"state": "1"})

    assert datetime.fromisoformat(runtime.health["last_successful_write"]) >= before
    seen = runtime.health["last_seen"][RANGE]
    assert (seen["value"], seen["unit"], seen["converted"]) == (260, "km", 260)


async def test_rows_that_failed_to_commit_do_not_count_as_a_write(archive_store, caplog):
    session = AsyncMock()
    session.commit.side_effect = RuntimeError("connection lost")
    runtime = _runtime()

    gas, fordpass = _branches(fordpass=WROTE)
    with (
        patch("db.engine.AsyncSessionLocal", new=FixedSessionFactory(session)),
        gas, fordpass, caplog.at_level("INFO", logger="lightningrod.hass"),
    ):
        await runtime._dispatch("sensor.fordpass_VIN_metrics", {"state": "1"})

    session.rollback.assert_awaited_once()
    assert runtime.health["last_successful_write"] is None
    assert runtime.health["last_seen"] == {}
    assert "branch=fordpass raised=True" in caplog.text


@pytest.mark.db
async def test_a_real_metrics_state_is_written_and_seen_and_an_unread_entity_is_not(
    monkeypatch, db_session
):
    """Nothing stubbed but the session factory: archive, adapter and health together."""
    import db.engine as db_engine
    import web.services.ingestion.raw_archive as archive_module

    factory = FixedSessionFactory(db_session)
    monkeypatch.setattr(db_engine, "AsyncSessionLocal", factory)
    monkeypatch.setattr(archive_module, "AsyncSessionLocal", factory)
    archive_module.raw_archive.reset()
    runtime = _runtime()

    await runtime._dispatch(entity_id("soc"), {"state": "85", "last_updated": AT.isoformat()})
    assert runtime.health["last_successful_write"] is None
    assert runtime.health["last_seen"] == {}

    await runtime._dispatch(
        entity_id("metrics"), metrics_state(AT, "OFF", 5000.0, xevBatteryRange=260)
    )
    assert runtime.health["last_successful_write"] is not None
    assert runtime.health["last_seen"][RANGE]["value"] == 260
    archive_module.raw_archive.reset()
