"""Fixtures for HA simulator tests."""

import pytest
import pytest_asyncio

from tests.test_ha_sim.simulator import HASimulator


@pytest_asyncio.fixture
async def ha_simulator():
    """Create and start an HA simulator, yield it, then stop."""
    sim = HASimulator()
    await sim.start()
    yield sim
    await sim.stop()


@pytest.fixture(autouse=True)
def reset_raw_archive():
    """The raw archive caches its settings; nothing else is held between events."""
    from web.services.ingestion.raw_archive import raw_archive

    raw_archive.reset()
    yield
    raw_archive.reset()
