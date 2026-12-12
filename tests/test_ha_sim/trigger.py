"""Manual trigger CLI for ad-hoc event injection into the HA simulator.

Usage::

    # Auto mode: start simulator, inject 10 random events, stop
    python -m tests.test_ha_sim.trigger --auto

    # Show the event a type would inject, against a running simulator
    python -m tests.test_ha_sim.trigger --host localhost --port 8765 charge
    python -m tests.test_ha_sim.trigger --host localhost --port 8765 trip
    python -m tests.test_ha_sim.trigger --host localhost --port 8765 metrics
    python -m tests.test_ha_sim.trigger --host localhost --port 8765 random
"""

import argparse
import asyncio
import json
import random
import sys
from datetime import UTC, datetime

import websockets

from tests.test_ha_fordpass.states import entity_id, events_state, metrics_state
from tests.test_ha_sim.simulator import HASimulator, make_charging_session_event

_DEVICE_ID = "TESTVIN001"


def _now() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


# The three entities the app reads; every other fordpass entity is only archived.
_EVENT_GENERATORS = {
    "charge": lambda: make_charging_session_event(
        device_id=_DEVICE_ID,
        energy_kwh=round(random.uniform(5.0, 60.0), 1),
        charge_type=random.choice(["DC_FAST", "AC_LEVEL_2", "AC_BASIC"]),
        network_name=random.choice(
            ["Electrify America", "ChargePoint", "EVgo", "Tesla Supercharger"]
        ),
        start_soc=round(random.uniform(5.0, 40.0), 0),
        end_soc=round(random.uniform(60.0, 100.0), 0),
    ),
    # Ford's trip record only adds detail to a drive already folded from metrics.
    "trip": lambda: (
        entity_id("events", _DEVICE_ID),
        events_state(
            _now(),
            distance=round(random.uniform(3.0, 130.0), 1),
            energy_wh=round(random.uniform(800.0, 30000.0), 0),
            duration=round(random.uniform(300.0, 7200.0), 0),
        ),
    ),
    "metrics": lambda: (
        entity_id("metrics", _DEVICE_ID),
        metrics_state(
            _now(),
            random.choice(["ON", "OFF"]),
            round(random.uniform(1000.0, 90000.0), 0),
            xevBatteryStateOfCharge=round(random.uniform(10.0, 100.0), 0),
        ),
    ),
}


def _random_event() -> tuple[str, dict]:
    """Generate a random event of any type."""
    event_type = random.choice(list(_EVENT_GENERATORS.keys()))
    return _EVENT_GENERATORS[event_type]()


async def _run_auto_mode() -> None:
    """Start a simulator, run 10 random events, then stop."""
    sim = HASimulator()
    await sim.start()
    print(f"Simulator started on {sim.ws_url}")

    events = [_random_event() for _ in range(10)]
    print(f"Injecting {len(events)} random events...")

    for i, (event_entity, new_state) in enumerate(events, 1):
        await sim.inject_event(event_entity, new_state)
        print(f"  [{i}/10] {event_entity.rsplit('_', 1)[-1]}")
        await asyncio.sleep(0.3)

    # Brief pause for dispatch
    await asyncio.sleep(0.5)
    await sim.stop()
    print("Done. Simulator stopped.")


async def _inject_to_running(host: str, port: int, event_type: str) -> None:
    """Connect to a running simulator and inject an event.

    Connects as a normal HA client, authenticates, subscribes, then
    prints any events received. The event must be injected externally
    (e.g., via another process that has access to the simulator object).

    For CLI use, this primarily serves as a connectivity test.
    """
    uri = f"ws://{host}:{port}"
    print(f"Connecting to {uri}...")

    async with websockets.connect(uri) as ws:
        # Auth handshake
        auth_required = json.loads(await ws.recv())
        print(f"  Received: {auth_required['type']}")

        await ws.send(json.dumps({
            "type": "auth",
            "access_token": "test-token-valid",
        }))
        auth_resp = json.loads(await ws.recv())
        print(f"  Auth: {auth_resp['type']}")

        if auth_resp["type"] != "auth_ok":
            print("Authentication failed!")
            return

        # Generate the event to display what would be injected
        if event_type == "random":
            event_entity, new_state = _random_event()
        elif event_type in _EVENT_GENERATORS:
            event_entity, new_state = _EVENT_GENERATORS[event_type]()
        else:
            print(f"Unknown event type: {event_type}")
            return

        print(f"  Event: {event_entity.rsplit('_', 1)[-1]}")
        print(f"  Entity: {event_entity}")
        print(f"  State keys: {list(new_state.get('attributes', {}).keys())}")
        print("Connected and authenticated. Event shown above would need to be")
        print("injected via the simulator object (e.g., sim.inject_event()).")


def main() -> None:
    """CLI entry point."""
    parser = argparse.ArgumentParser(
        description="HA Simulator manual trigger for ad-hoc event injection",
    )
    parser.add_argument(
        "--host",
        default="localhost",
        help="Simulator host (default: localhost)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8765,
        help="Simulator port (default: 8765)",
    )
    parser.add_argument(
        "--auto",
        action="store_true",
        help="Start simulator, inject 10 random events, then stop",
    )
    parser.add_argument(
        "event_type",
        nargs="?",
        choices=[*_EVENT_GENERATORS, "random"],
        help="Type of event to inject",
    )

    args = parser.parse_args()

    if args.auto:
        asyncio.run(_run_auto_mode())
    elif args.event_type:
        asyncio.run(_inject_to_running(args.host, args.port, args.event_type))
    else:
        parser.print_help()
        sys.exit(1)


if __name__ == "__main__":
    main()
