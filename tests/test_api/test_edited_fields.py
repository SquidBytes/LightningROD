"""Routes that save a user's change record which fields the user set."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from html.parser import HTMLParser

import pytest
from sqlalchemy import select

from db.models.charging_session import EVChargingSession
from tests.factories.locations import LocationLookupFactory
from tests.factories.networks import NetworkFactory
from tests.factories.sessions import ChargingSessionFactory
from tests.factories.vehicles import VehicleFactory

pytestmark = pytest.mark.db


class _SubmittedForm(HTMLParser):
    """The fields a browser would send from a rendered form left as it is."""

    def __init__(self) -> None:
        super().__init__()
        self.fields: dict[str, str] = {}
        self._select: str | None = None

    def handle_starttag(self, tag, attrs):
        attr = dict(attrs)
        name = attr.get("name")
        if tag == "input" and name:
            if attr.get("type") in ("checkbox", "radio"):
                if "checked" in attr:
                    self.fields[name] = attr.get("value") or "on"
            else:
                self.fields[name] = attr.get("value") or ""
        elif tag == "select" and name:
            self._select = name
        elif tag == "option" and self._select:
            if "selected" in attr or self._select not in self.fields:
                self.fields[self._select] = attr.get("value") or ""

    def handle_endtag(self, tag):
        if tag == "select":
            self._select = None


async def _ingested_session(db, **overrides) -> EVChargingSession:
    """A session whose stored values are finer than the form shows them."""
    vehicle = await VehicleFactory.create(db)
    values = {
        "device_id": vehicle.device_id,
        "source_system": "fcon",
        "charge_type": "AC",
        "location_name": "Garage",
        "location_type": "home",
        "energy_kwh": 42.337,
        "cost": Decimal("12.34"),
        "start_soc": 45.4,
        "end_soc": 80.6,
        "session_start_utc": datetime(2026, 8, 24, 20, 0, 37, tzinfo=UTC),
        "session_end_utc": datetime(2026, 8, 24, 22, 10, 12, tzinfo=UTC),
        "charge_duration_seconds": 3725.0,
        "plugged_in_duration_seconds": 7801.0,
        "max_power": 11.26,
        "min_power": 1.04,
        "charging_kw": 9.87,
        "charging_voltage": 239.6,
        "charging_amperage": 47.7,
        "distance_added": 55.55,
        "evse_voltage": 240.4,
        "evse_kw": 11.04,
        "evse_energy_kwh": 44.127,
    }
    session = await ChargingSessionFactory.create(db, **{**values, **overrides})
    await db.commit()
    return session


async def _prefilled_form(client, session_id: int) -> dict[str, str]:
    response = await client.get(f"/charging/sessions/{session_id}/modal")
    assert response.status_code == 200
    form = _SubmittedForm()
    form.feed(response.text)
    return form.fields


async def _edited(db, session_id: int) -> list[str]:
    return await db.scalar(
        select(EVChargingSession.edited_fields)
        .where(EVChargingSession.id == session_id)
        .execution_options(populate_existing=True)
    )


async def test_saving_the_session_form_unchanged_marks_nothing(client, db_session):
    session = await _ingested_session(db_session)
    form = await _prefilled_form(client, session.id)
    assert form["energy_kwh"] == "42.34"

    response = await client.put(f"/charging/sessions/{session.id}", data=form)

    assert response.status_code == 200
    assert await _edited(db_session, session.id) == []


@pytest.mark.parametrize(
    ("form_field", "typed", "column"),
    [
        ("energy_kwh", "40.00", "energy_kwh"),
        ("cost", "9.99", "cost"),
        ("start_soc", "46", "start_soc"),
        ("charge_duration_minutes", "70", "charge_duration_seconds"),
        ("session_time", "21:15", "session_start_utc"),
        ("distance_added", "20.0", "distance_added"),
        ("location_type", "public", "location_type"),
        ("location_name", "Driveway", "location_name"),
        ("evse_kw", "7.2", "evse_kw"),
    ],
)
async def test_saving_one_field_in_the_session_form_marks_that_field_only(
    client, db_session, form_field, typed, column
):
    session = await _ingested_session(db_session)
    form = await _prefilled_form(client, session.id)

    response = await client.put(
        f"/charging/sessions/{session.id}", data={**form, form_field: typed}
    )

    assert response.status_code == 200
    assert await _edited(db_session, session.id) == [column]


@pytest.mark.parametrize(
    ("form_field", "shown", "typed", "column"),
    [
        ("end_soc", "81", "80", "end_soc"),
        ("energy_kwh", "42.34", "42.33", "energy_kwh"),
        ("charge_duration_minutes", "59", "60", "charge_duration_seconds"),
    ],
)
async def test_an_edit_smaller_than_the_form_rounding_is_still_marked(
    client, db_session, form_field, shown, typed, column
):
    session = await _ingested_session(db_session, charge_duration_seconds=3590.0)
    form = await _prefilled_form(client, session.id)
    assert form[form_field] == shown

    unchanged = await client.put(f"/charging/sessions/{session.id}", data=form)
    assert unchanged.status_code == 200
    assert await _edited(db_session, session.id) == []

    response = await client.put(
        f"/charging/sessions/{session.id}", data={**form, form_field: typed}
    )

    assert response.status_code == 200
    assert await _edited(db_session, session.id) == [column]


async def test_picking_a_location_marks_the_location_and_not_what_follows_from_it(
    client, db_session
):
    network = await NetworkFactory.create(db_session)
    place = await LocationLookupFactory.create(
        db_session, network_id=network.id, location_name="Work", is_verified=True
    )
    session = await _ingested_session(db_session, network_id=network.id)
    form = await _prefilled_form(client, session.id)

    response = await client.put(
        f"/charging/sessions/{session.id}", data={**form, "location_id": str(place.id)}
    )

    assert response.status_code == 200
    assert await _edited(db_session, session.id) == ["location_id"]
    assert await db_session.scalar(
        select(EVChargingSession.location_name).where(EVChargingSession.id == session.id)
    ) == "Work"


async def test_a_later_save_keeps_the_fields_marked_before(client, db_session):
    session = await _ingested_session(db_session)
    form = await _prefilled_form(client, session.id)
    await client.put(f"/charging/sessions/{session.id}", data={**form, "start_soc": "46"})

    form = await _prefilled_form(client, session.id)
    await client.put(f"/charging/sessions/{session.id}", data={**form, "end_soc": "90"})

    assert await _edited(db_session, session.id) == ["end_soc", "start_soc"]


@pytest.mark.parametrize(
    ("form_field", "value", "column"),
    [
        ("bulk_charge_type", "DC", "charge_type"),
        ("bulk_cost", "4.50", "cost"),
        ("bulk_location_name", "Depot", "location_name"),
    ],
)
async def test_a_bulk_edit_marks_the_field_it_set_on_every_selected_session(
    client, db_session, form_field, value, column
):
    first = await _ingested_session(db_session)
    second = await _ingested_session(db_session)
    untouched = await _ingested_session(db_session)

    response = await client.put(
        "/charging/sessions/bulk",
        data={"session_ids": f"{first.id},{second.id}", form_field: value},
    )

    assert response.status_code == 200
    assert await _edited(db_session, first.id) == [column]
    assert await _edited(db_session, second.id) == [column]
    assert await _edited(db_session, untouched.id) == []


async def test_an_imported_row_has_every_imported_field_marked(client, db_session):
    vehicle = await VehicleFactory.create(db_session)
    await db_session.commit()
    row = {
        "_row_index": 0,
        "_status": "new",
        "session_id": "00000000-0000-4000-8000-0000000000e1",
        "session_start_utc": "2026-08-24T20:00:00+00:00",
        "energy_kwh": 31.5,
        "cost": "7.25",
        "location_name": "Mall",
        "location_type": "public",
        "charge_type": "DC",
        "is_free": False,
        "end_soc": None,
        "source_system": "csv_import",
        "is_complete": True,
    }

    response = await client.post(
        "/settings/import/execute",
        data={
            "import_data": json.dumps([row]),
            "selected_rows": "0",
            "import_vehicle_id": str(vehicle.id),
        },
    )

    assert response.status_code == 200
    imported = await db_session.scalar(
        select(EVChargingSession).where(EVChargingSession.source_system == "csv_import")
    )
    assert imported.edited_fields == [
        "charge_type", "cost", "energy_kwh", "is_free",
        "location_name", "location_type", "session_start_utc",
    ]


async def test_an_import_does_not_mark_the_location_the_app_resolved(client, db_session):
    vehicle = await VehicleFactory.create(db_session)
    await db_session.commit()
    row = {
        "_row_index": 0,
        "_status": "new",
        "session_id": "00000000-0000-4000-8000-0000000000e2",
        "session_start_utc": "2026-08-25T20:00:00+00:00",
        "energy_kwh": 12.0,
        "address": "1 Example Street",
        "evse_source": "manual",
        "source_system": "csv_import",
        "is_complete": True,
    }

    response = await client.post(
        "/settings/import/execute",
        data={
            "import_data": json.dumps([row]),
            "selected_rows": "0",
            "import_vehicle_id": str(vehicle.id),
        },
    )

    assert response.status_code == 200
    imported = await db_session.scalar(
        select(EVChargingSession).where(EVChargingSession.source_system == "csv_import")
    )
    assert imported.location_id is not None
    assert imported.edited_fields == ["address", "energy_kwh", "session_start_utc"]
