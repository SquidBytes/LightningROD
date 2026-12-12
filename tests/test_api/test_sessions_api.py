"""API integration tests for charging session endpoints."""

from decimal import Decimal

import pytest
from sqlalchemy import select

from db.models.charging_session import EVChargingSession
from tests.factories.locations import LocationLookupFactory
from tests.factories.networks import NetworkFactory
from tests.factories.sessions import ChargingSessionFactory
from tests.factories.vehicles import VehicleFactory


@pytest.mark.db
async def test_sessions_list_returns_200(client, db_session):
    """GET /charging/sessions returns 200."""
    response = await client.get("/charging/sessions")
    assert response.status_code == 200
    assert "Charging Sessions" in response.text


@pytest.mark.db
async def test_sessions_list_contains_table_structure(client, db_session):
    """GET /charging/sessions renders the sessions page with expected structure."""
    vehicle = await VehicleFactory.create(db_session)
    await ChargingSessionFactory.create(
        db_session,
        device_id=vehicle.device_id,
        energy_kwh=42.5,
    )
    response = await client.get("/charging/sessions")
    assert response.status_code == 200
    # Page structure assertions
    assert "sessions-table-region" in response.text
    assert "Add Session" in response.text


@pytest.mark.db
async def test_session_detail_returns_200(client, db_session):
    """GET /charging/sessions/{id}/detail returns 200 for existing session."""
    vehicle = await VehicleFactory.create(db_session)
    session = await ChargingSessionFactory.create(
        db_session,
        device_id=vehicle.device_id,
    )
    response = await client.get(f"/charging/sessions/{session.id}/detail")
    assert response.status_code == 200


@pytest.mark.db
async def test_session_new_modal_returns_200(client, db_session):
    """GET /charging/sessions/new/modal returns the new session form."""
    response = await client.get("/charging/sessions/new/modal")
    assert response.status_code == 200


@pytest.mark.db
async def test_bulk_update_sets_location_id(client, db_session):
    """PUT /charging/sessions/bulk applies bulk_location_id to selected sessions."""
    vehicle = await VehicleFactory.create(db_session)
    net = await NetworkFactory.create(db_session)
    loc = await LocationLookupFactory.create(db_session, network_id=net.id)
    session = await ChargingSessionFactory.create(
        db_session,
        device_id=vehicle.device_id,
    )
    await db_session.commit()

    response = await client.put(
        "/charging/sessions/bulk",
        data={
            "session_ids": str(session.id),
            "bulk_network_id": str(net.id),
            "bulk_location_id": str(loc.id),
        },
    )
    assert response.status_code == 200

    # Reload the session via a fresh query to confirm persisted values
    result = await db_session.execute(
        select(EVChargingSession).where(EVChargingSession.id == session.id)
    )
    reloaded = result.scalar_one()
    await db_session.refresh(reloaded)
    assert reloaded.location_id == loc.id
    assert reloaded.network_id == net.id


@pytest.mark.db
async def test_bulk_delete_removes_only_selected_sessions(client, db_session):
    """POST /charging/sessions/bulk-delete deletes the selected rows and nothing else."""
    vehicle = await VehicleFactory.create(db_session)
    doomed = [
        await ChargingSessionFactory.create(db_session, device_id=vehicle.device_id)
        for _ in range(2)
    ]
    kept = await ChargingSessionFactory.create(
        db_session, device_id=vehicle.device_id, duplicate_of_id=doomed[0].id,
    )
    doomed_ids = [s.id for s in doomed]
    kept_id = kept.id

    response = await client.post(
        "/charging/sessions/bulk-delete",
        data={"session_ids": ",".join(str(i) for i in doomed_ids)},
    )
    assert response.status_code == 200
    assert '"count": 2' in response.headers["HX-Trigger"]

    db_session.expire_all()
    remaining = (await db_session.execute(select(EVChargingSession.id))).scalars().all()
    assert remaining == [kept_id]


@pytest.mark.db
async def test_bulk_delete_rejects_empty_selection(client, db_session):
    response = await client.post("/charging/sessions/bulk-delete", data={"session_ids": ""})
    assert response.status_code == 422


@pytest.mark.db
async def test_locations_by_network_returns_options(client, db_session):
    """GET /locations/by-network returns <option> fragment filtered by network."""
    net = await NetworkFactory.create(db_session)
    loc_a = await LocationLookupFactory.create(
        db_session, network_id=net.id, location_name="Alpha Station", is_verified=True
    )
    # Location for a different network — must not appear
    other_net = await NetworkFactory.create(db_session)
    await LocationLookupFactory.create(
        db_session, network_id=other_net.id, location_name="Bravo Station", is_verified=True
    )
    await db_session.commit()

    response = await client.get(f"/locations/by-network?network_id={net.id}")
    assert response.status_code == 200
    body = response.text
    assert f'value="{loc_a.id}"' in body
    assert "Alpha Station" in body
    assert "Bravo Station" not in body


@pytest.mark.db
async def test_locations_by_network_without_id_returns_placeholder(client, db_session):
    """GET /locations/by-network with no network_id returns a placeholder option."""
    response = await client.get("/locations/by-network")
    assert response.status_code == 200
    assert "select network first" in response.text.lower()


@pytest.mark.db
async def test_locations_by_network_tolerates_empty_and_garbage_id(client, db_session):
    """The combobox's cleared/partial-typed state sends network_id= (empty) —
    it must reset the options, not 422 and leave stale ones in the select."""
    for qs in ("network_id=", "network_id=notanumber"):
        response = await client.get(f"/locations/by-network?{qs}")
        assert response.status_code == 200
        assert "select network first" in response.text.lower()


@pytest.mark.db
async def test_create_session_inherits_network_from_location(client, db_session):
    """POST /charging/sessions with a location_id but no network_id inherits the
    network from the resolved location. Mirrors the manual-add flow where a
    user picks a known station from the dropdown without restating its network.
    """
    await VehicleFactory.create(db_session)
    net = await NetworkFactory.create(db_session)
    loc = await LocationLookupFactory.create(
        db_session, network_id=net.id, location_name="Inherit Station"
    )
    await db_session.commit()

    response = await client.post(
        "/charging/sessions",
        data={
            "session_date": "2026-04-01",
            "session_time": "10:00",
            "energy_kwh": "33.0",
            "location_id": str(loc.id),
            # network_id intentionally omitted
        },
    )
    assert response.status_code == 200

    result = await db_session.execute(
        select(EVChargingSession).where(EVChargingSession.location_id == loc.id)
    )
    created = result.scalar_one()
    await db_session.refresh(created)
    assert created.network_id == net.id


@pytest.mark.db
async def test_sessions_export_csv(client, db_session):
    """GET /charging/sessions/export.csv streams the filtered sessions."""
    vehicle = await VehicleFactory.create(db_session)
    await ChargingSessionFactory.create(
        db_session,
        device_id=vehicle.device_id,
        charge_type="DC",
        energy_kwh=33.3,
        location_name="Export Test Stop",
    )
    response = await client.get("/charging/sessions/export.csv")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert "attachment" in response.headers["content-disposition"]
    body = response.text
    assert body.splitlines()[0].startswith("start (")
    assert "Export Test Stop" in body
    assert "33.30" in body


@pytest.mark.db
async def test_sessions_export_csv_includes_record_metadata(client, db_session):
    """Each exported row carries its session id and provenance."""
    import csv
    import io

    vehicle = await VehicleFactory.create(db_session)
    session = await ChargingSessionFactory.create(
        db_session, device_id=vehicle.device_id, source_system="ha_fordpass",
    )
    response = await client.get("/charging/sessions/export.csv")
    rows = list(csv.DictReader(io.StringIO(response.text)))
    assert len(rows) == 1
    assert rows[0]["session_id"] == str(session.session_id)
    assert rows[0]["source_system"] == "ha_fordpass"
    assert any(k.startswith("ingested_at (") and rows[0][k] for k in rows[0])
    assert any(k.startswith("original_timestamp (") for k in rows[0])


@pytest.mark.db
async def test_sessions_export_csv_exports_more_than_one_page(client, db_session):
    """Regression #82: export must return every row, not the 25-row page cap."""
    vehicle = await VehicleFactory.create(db_session)
    for i in range(30):
        await ChargingSessionFactory.create(
            db_session, device_id=vehicle.device_id, location_name=f"Stop {i:02d}",
        )
    response = await client.get("/charging/sessions/export.csv")
    assert response.status_code == 200
    data_rows = response.text.splitlines()[1:]  # drop header
    assert len(data_rows) == 30


@pytest.mark.db
async def test_sessions_export_csv_honors_charge_type_filter(client, db_session):
    vehicle = await VehicleFactory.create(db_session)
    await ChargingSessionFactory.create(
        db_session, device_id=vehicle.device_id, charge_type="AC",
        location_name="AC Only Stop",
    )
    await ChargingSessionFactory.create(
        db_session, device_id=vehicle.device_id, charge_type="DC",
        location_name="DC Only Stop",
    )
    response = await client.get("/charging/sessions/export.csv?charge_type=DC")
    assert response.status_code == 200
    assert "DC Only Stop" in response.text
    assert "AC Only Stop" not in response.text


@pytest.mark.db
async def test_create_session_parses_cost_text_to_the_cent(client, db_session):
    """POST /charging/sessions reads the cost field as exact text and rounds half up."""
    response = await client.post(
        "/charging/sessions",
        data={"session_date": "2026-03-01", "energy_kwh": "61.3", "cost": "29.425"},
    )
    assert response.status_code == 200

    session = (
        await db_session.execute(
            select(EVChargingSession).where(EVChargingSession.energy_kwh == 61.3)
        )
    ).scalar_one()
    assert session.cost == Decimal("29.43")
    assert session.cost_source == "manual"


@pytest.mark.db
async def test_csv_export_keeps_two_decimal_places(client, db_session):
    """The exported cost column prints whole dollars with their cents."""
    vehicle = await VehicleFactory.create(db_session)
    await ChargingSessionFactory.create(
        db_session, device_id=vehicle.device_id, cost=Decimal("15"), energy_kwh=40.0
    )

    response = await client.get("/charging/sessions/export.csv")

    assert response.status_code == 200
    assert ",15.00," in response.text


@pytest.mark.db
async def test_update_session_takes_the_picked_locations_name(client, db_session):
    """PUT /charging/sessions/{id} with a location_id stores that location's name,
    whatever text the name box still holds."""
    vehicle = await VehicleFactory.create(db_session)
    net = await NetworkFactory.create(db_session, network_name="WorkNet")
    loc = await LocationLookupFactory.create(
        db_session, network_id=net.id, location_name="Work", is_verified=True
    )
    session = await ChargingSessionFactory.create(
        db_session, device_id=vehicle.device_id, location_name="Unknown Location"
    )
    await db_session.commit()

    response = await client.put(
        f"/charging/sessions/{session.id}",
        data={
            "network_id": str(net.id),
            "location_id": str(loc.id),
            "location_name": "Unknown Location",
        },
    )

    assert response.status_code == 200
    reloaded = (
        await db_session.execute(
            select(EVChargingSession)
            .where(EVChargingSession.id == session.id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert reloaded.location_id == loc.id
    assert reloaded.location_name == "Work"
