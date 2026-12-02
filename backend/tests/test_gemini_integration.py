"""Fuel entry submissions derive and verify values from uploaded photos."""

import io

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import Base, get_db
from app.core.security import create_access_token
from app.main import app
from app.models import FuelEntry, PetrolPump, UploadedPhoto, User, Vehicle


def make_image_bytes():
    image = Image.new("RGB", (1400, 300), "white")
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture
def gemini_client(monkeypatch):
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    testing_session = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)

    with testing_session() as db:
        owner = User(
            id="gemini-owner",
            username="gemini_owner",
            password_hash="h",
            role="owner",
            is_active=True,
        )
        operator = User(
            id="gemini-op", username="gemini_op", password_hash="h", role="operator", is_active=True
        )
        vehicle = Vehicle(
            id="gemini-veh", vehicle_number="MP-12-H-0497", initial_odometer=44000.0, is_active=True
        )
        pump = PetrolPump(
            id="gemini-pump",
            name="Gemini Test Pump",
            latitude=18.5204,
            longitude=73.8567,
            radius_meters=150.0,
            is_active=True,
        )
        db.add_all([owner, operator, vehicle, pump])
        db.commit()

    def override_get_db():
        db = testing_session()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    op_headers = {"Authorization": f"Bearer {create_access_token('gemini-op', 'operator')}"}
    owner_headers = {"Authorization": f"Bearer {create_access_token('gemini-owner', 'owner')}"}

    try:
        with TestClient(app) as client:
            yield client, op_headers, owner_headers, testing_session
    finally:
        app.dependency_overrides.pop(get_db, None)
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


def _submit_with_images(client, op_headers):
    gps_res = client.post(
        "/api/fuel-entries/verify-location",
        headers=op_headers,
        json={
            "petrol_pump_id": "gemini-pump",
            "latitude": 18.5204,
            "longitude": 73.8567,
            "accuracy_m": 10.0,
        },
    )
    assert gps_res.status_code == 200
    gps_token = gps_res.json()["gps_verification_token"]

    uploads = []
    for photo_type in ("PLATE", "ODOMETER", "PUMP_DISPLAY", "RECEIPT"):
        response = client.post(
            "/api/fuel-entries/upload-photo",
            headers=op_headers,
            data={
                "photo_type": photo_type,
                "petrol_pump_id": "gemini-pump",
                "gps_verification_token": gps_token,
            },
            files={
                "file": (
                    f"{photo_type.lower()}.png",
                    io.BytesIO(make_image_bytes()),
                    "image/png",
                )
            },
        )
        assert response.status_code == 200, response.text
        uploads.append({"photo_type": photo_type, "photo_id": response.json()["photo_id"]})

    return client.post(
        "/api/fuel-entries/",
        headers=op_headers,
        json={
            "vehicle_id": "gemini-veh",
            "petrol_pump_id": "gemini-pump",
            "gps_verification_token": gps_token,
            "latitude": 18.5204,
            "longitude": 73.8567,
            "accuracy_m": 10.0,
            "photos": uploads,
        },
    )


def test_submission_uses_gemini_readings_and_owner_reviews(gemini_client, monkeypatch):
    from app.routes import fuel_entries

    client, op_headers, owner_headers, testing_session = gemini_client
    calls = []

    def fake_extract(images):
        calls.append(images)
        return {
            "plate": "MP12H0497",
            "odometer": 45600,
            "pump_amount": 2550.25,
            "pump_volume": 25.5,
            "receipt_amount": 2550.25,
            "receipt_volume": 25.5,
        }

    monkeypatch.setattr(fuel_entries, "extract_fuel_readings", fake_extract)
    response = _submit_with_images(client, op_headers)

    assert response.status_code == 201, response.text
    data = response.json()
    assert data["current_odometer"] == 45600
    assert data["fuel_litres"] == 25.5
    assert data["fuel_amount"] == 2550.25
    assert data["status"] == "PENDING"
    assert len(calls) == 1
    assert set(calls[0]) == {"PLATE", "ODOMETER", "PUMP_DISPLAY", "RECEIPT"}
    assert all(
        image_bytes and mime_type == "image/png" for image_bytes, mime_type in calls[0].values()
    )

    with testing_session() as db:
        assert db.query(FuelEntry).count() == 1
        uploaded = db.query(UploadedPhoto).all()
        assert len(uploaded) == 4
        assert all(photo.is_used and photo.fuel_entry_id == data["id"] for photo in uploaded)

    detail = client.get(f"/api/fuel-entries/{data['id']}", headers=owner_headers)
    assert detail.status_code == 200
    assert detail.json()["fuel_amount"] == 2550.25


def test_submission_rejects_receipt_that_disagrees_with_pump(gemini_client, monkeypatch):
    from app.routes import fuel_entries

    client, op_headers, _, testing_session = gemini_client
    monkeypatch.setattr(
        fuel_entries,
        "extract_fuel_readings",
        lambda _images: {
            "plate": "MP12H0497",
            "odometer": 45600,
            "pump_amount": 2550.25,
            "pump_volume": 25.5,
            "receipt_amount": 2551,
            "receipt_volume": 25.5,
        },
    )
    response = _submit_with_images(client, op_headers)

    assert response.status_code == 422
    assert "RECEIPT photo: total amount does not match PUMP_DISPLAY." in response.json()["detail"]
    with testing_session() as db:
        assert db.query(FuelEntry).count() == 0
        assert not any(photo.is_used for photo in db.query(UploadedPhoto).all())


def test_submission_returns_clear_error_when_gemini_times_out(gemini_client, monkeypatch):
    from app.core.gemini import GeminiRequestError
    from app.routes import fuel_entries

    client, op_headers, _, _ = gemini_client

    def fail_with_timeout(_images):
        raise GeminiRequestError("Gemini image reading timed out.")

    monkeypatch.setattr(fuel_entries, "extract_fuel_readings", fail_with_timeout)
    response = _submit_with_images(client, op_headers)

    assert response.status_code == 502
    assert response.json()["detail"] == "Gemini image reading timed out."
