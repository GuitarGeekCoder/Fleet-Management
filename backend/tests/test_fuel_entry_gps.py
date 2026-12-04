"""
Fuel Entry GPS Integration Tests
"""

import io
import os
import tempfile

_test_db_dir = tempfile.TemporaryDirectory()
os.environ.setdefault(
    "DATABASE_URL",
    f"sqlite:///{_test_db_dir.name}/fuel_test.db",
)

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.main import app as fastapi_app
from app.core.database import Base, get_db
from app.core.security import create_access_token
from app.models import (
    User,
    Vehicle,
    PetrolPump,
    FuelEntry,
)


def make_jpeg_bytes():
    buffer = io.BytesIO()
    Image.new("RGB", (20, 20), "white").save(buffer, format="JPEG")
    return buffer.getvalue()


def seed_three_photos(client, headers, pump_id, gps_token):
    photos = []
    for photo_type in ("FUEL_TANK", "ODOMETER", "PUMP_DISPLAY", "RECEIPT"):
        response = client.post(
            "/api/fuel-entries/upload-photo",
            headers=headers,
            data={
                "photo_type": photo_type,
                "petrol_pump_id": pump_id,
                "gps_verification_token": gps_token,
            },
            files={
                "file": (
                    f"{photo_type.lower()}.jpg",
                    make_jpeg_bytes(),
                    "image/jpeg",
                )
            },
        )
        assert response.status_code == 200, response.text
        photos.append({"photo_type": photo_type, "photo_id": response.json()["photo_id"]})

    return photos


def get_gps_token(client, headers, pump_id):
    response = client.post(
        "/api/fuel-entries/verify-location",
        headers=headers,
        json={
            "petrol_pump_id": pump_id,
            "latitude": 23.2599,
            "longitude": 77.4126,
            "accuracy_m": 10,
        },
    )

    assert response.status_code == 200, response.text

    return response.json()["gps_verification_token"]


@pytest.fixture
def test_client():
    test_engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    TestingSession = sessionmaker(
        autocommit=False,
        autoflush=False,
        bind=test_engine,
    )

    Base.metadata.create_all(bind=test_engine)

    def override_get_db():
        db = TestingSession()
        try:
            yield db
        finally:
            db.close()

    fastapi_app.dependency_overrides[get_db] = override_get_db

    try:
        with TestClient(fastapi_app) as client:
            yield client, TestingSession
    finally:
        fastapi_app.dependency_overrides.pop(get_db, None)
        Base.metadata.drop_all(bind=test_engine)
        test_engine.dispose()


def test_fuel_entry_requires_login(test_client):
    client, _ = test_client

    response = client.post(
        "/api/fuel-entries/",
        json={},
    )

    assert response.status_code == 401


def test_fuel_entry_without_gps(test_client):
    client, _ = test_client

    response = client.post(
        "/api/fuel-entries/",
        json={
            "vehicle_id": "test-vehicle",
            "petrol_pump_id": "test-pump",
            "current_odometer": 1200,
            "fuel_litres": 20,
        },
    )

    assert response.status_code == 401


def test_fuel_entry_gps_validation(test_client, monkeypatch):
    from app.routes import fuel_entries
    from conftest import gemini_readings

    monkeypatch.setattr(
        fuel_entries,
        "extract_fuel_readings",
        lambda _images: gemini_readings(1100.0, 20.0),
    )
    monkeypatch.setattr(fuel_entries, "read_image", lambda _reference, _kind: b"test-image")
    client, TestingSession = test_client

    # Create test operator, vehicle and petrol pump.
    with TestingSession() as db:
        operator = User(
            username="gps_test_operator",
            password_hash="test_hash",
            role="operator",
            is_active=True,
        )

        vehicle = Vehicle(
            vehicle_number="TEST-GPS-123",
            current_odometer=1000,
            is_active=True,
        )

        pump = PetrolPump(
            name="Test Petrol Pump",
            latitude=23.2599,
            longitude=77.4126,
            radius_meters=100,
            is_active=True,
        )

        db.add_all([operator, vehicle, pump])
        db.commit()

        operator_id = operator.id
        vehicle_id = vehicle.id
        pump_id = pump.id

    token = create_access_token(
        subject=operator_id,
        role="operator",
    )

    headers = {"Authorization": f"Bearer {token}"}

    gps_token = get_gps_token(client, headers, pump_id)
    payload = {
        "vehicle_id": vehicle_id,
        "petrol_pump_id": pump_id,
        "driver_name": "Test Driver",
        "gps_verification_token": gps_token,
        "photos": seed_three_photos(client, headers, pump_id, gps_token),
    }

    # Missing GPS -> 422
    response = client.post(
        "/api/fuel-entries/",
        json=payload,
        headers=headers,
    )

    assert response.status_code == 422, response.text

    # Outside authorized petrol pump -> 403
    response = client.post(
        "/api/fuel-entries/",
        json={
            **payload,
            "latitude": 23.2700,
            "longitude": 77.4200,
            "accuracy_m": 10,
        },
        headers=headers,
    )

    assert response.status_code == 403, response.text

    # Inaccurate GPS -> 403
    response = client.post(
        "/api/fuel-entries/",
        json={
            **payload,
            "latitude": 23.2599,
            "longitude": 77.4126,
            "accuracy_m": 80,
        },
        headers=headers,
    )

    assert response.status_code == 403, response.text

    # The removed refill-type field is no longer accepted by the API.
    response = client.post(
        "/api/fuel-entries/",
        json={
            **payload,
            "is_full_tank": True,
            "latitude": 23.2599,
            "longitude": 77.4126,
            "accuracy_m": 10,
        },
        headers=headers,
    )
    assert response.status_code == 422, response.text

    # Rejected requests must not create records.
    with TestingSession() as db:
        assert db.query(FuelEntry).count() == 0

    # Valid GPS -> 201
    response = client.post(
        "/api/fuel-entries/",
        json={
            **payload,
            "latitude": 23.2599,
            "longitude": 77.4126,
            "accuracy_m": 10,
        },
        headers=headers,
    )

    assert response.status_code == 201, response.text

    data = response.json()

    assert "is_full_tank" not in data
    assert data["is_location_verified"] is True
    assert data["distance_from_pump_m"] == 0.0

    with TestingSession() as db:
        assert db.query(FuelEntry).count() == 1


def test_verify_location_requires_login(test_client):
    client, _ = test_client

    response = client.post(
        "/api/fuel-entries/verify-location",
        json={},
    )

    assert response.status_code == 401


@pytest.mark.parametrize(
    "latitude, longitude, accuracy, expected_status",
    [
        (23.2599, 77.4126, 10, 200),
        (23.2700, 77.4200, 10, 403),
        (23.2599, 77.4126, 80, 403),
        (100, 77.4126, 10, 422),
    ],
)
def test_verify_location(
    test_client,
    latitude,
    longitude,
    accuracy,
    expected_status,
):
    client, TestingSession = test_client

    with TestingSession() as db:
        operator = User(
            username="location_operator",
            password_hash="test_hash",
            role="operator",
            is_active=True,
        )

        pump = PetrolPump(
            name="Test Pump",
            latitude=23.2599,
            longitude=77.4126,
            radius_meters=100,
            is_active=True,
        )

        db.add_all([operator, pump])
        db.commit()

        operator_id = operator.id
        pump_id = pump.id

    token = create_access_token(
        subject=operator_id,
        role="operator",
    )

    response = client.post(
        "/api/fuel-entries/verify-location",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "petrol_pump_id": pump_id,
            "latitude": latitude,
            "longitude": longitude,
            "accuracy_m": accuracy,
        },
    )

    assert response.status_code == expected_status, response.text

    if expected_status == 200:
        assert response.json()["is_location_verified"] is True
        assert response.json()["gps_verification_token"]

    # GPS verification must not create a fuel entry.
    with TestingSession() as db:
        assert db.query(FuelEntry).count() == 0


def test_full_to_full_mileage(test_client, monkeypatch):
    from app.routes import fuel_entries
    from conftest import gemini_readings

    readings = [
        gemini_readings(odo, litres)
        for odo, litres, _ in [
            (45000, 50, 20.0),
            (45200, 20, 10.0),
            (45400, 30, 6.67),
            (45600, 50, 4.0),
            (46200, 100, 6.0),
        ]
    ]
    readings.append(gemini_readings(46200, 100))
    calls = iter(readings)
    monkeypatch.setattr(fuel_entries, "extract_fuel_readings", lambda _images: next(calls))
    monkeypatch.setattr(fuel_entries, "read_image", lambda _reference, _kind: b"test-image")
    client, TestingSession = test_client

    with TestingSession() as db:
        operator = User(
            username="mileage_operator",
            password_hash="test_hash",
            role="operator",
            is_active=True,
        )

        vehicle = Vehicle(
            vehicle_number="TEST-MILEAGE-01",
            current_odometer=44000,
            is_active=True,
        )

        pump = PetrolPump(
            name="Mileage Test Pump",
            latitude=23.2599,
            longitude=77.4126,
            radius_meters=100,
            is_active=True,
        )

        db.add_all([operator, vehicle, pump])
        db.commit()

        operator_id = operator.id
        vehicle_id = vehicle.id
        pump_id = pump.id

    token = create_access_token(
        subject=operator_id,
        role="operator",
    )

    headers = {"Authorization": f"Bearer {token}"}

    payload = {
        "vehicle_id": vehicle_id,
        "petrol_pump_id": pump_id,
        "driver_name": "Test Driver",
        "gps_verification_token": get_gps_token(client, headers, pump_id),
        "latitude": 23.2599,
        "longitude": 77.4126,
        "accuracy_m": 10,
    }

    # Odometer, litres, expected mileage.
    scenarios = [
        (45000, 50, 20.0),
        (45200, 20, 10.0),
        (45400, 30, 6.67),
        (45600, 50, 4.0),
        (46200, 100, 6.0),
    ]

    for odometer, litres, expected in scenarios:
        response = client.post(
            "/api/fuel-entries/",
            headers=headers,
            json={
                **payload,
                "photos": seed_three_photos(
                    client, headers, pump_id, payload["gps_verification_token"]
                ),
            },
        )

        assert response.status_code == 201, response.text
        assert response.json()["mileage_kmpl"] == expected

    with TestingSession() as db:
        assert db.query(FuelEntry).count() == 1

    # Duplicate odometer submission must fail.
    response = client.post(
        "/api/fuel-entries/",
        headers=headers,
        json={
            **payload,
            "photos": seed_three_photos(
                client, headers, pump_id, payload["gps_verification_token"]
            ),
        },
    )

    assert response.status_code == 422, response.text

    with TestingSession() as db:
        assert db.query(FuelEntry).count() == 1


def test_owner_review_and_mileage(test_client, monkeypatch):
    from app.routes import fuel_entries
    from conftest import gemini_readings

    readings = iter(
        (
            gemini_readings(45000, 50),
            gemini_readings(45200, 20),
            gemini_readings(45600, 80),
        )
    )
    monkeypatch.setattr(fuel_entries, "extract_fuel_readings", lambda _images: next(readings))
    monkeypatch.setattr(fuel_entries, "read_image", lambda _reference, _kind: b"test-image")
    client, TestingSession = test_client

    with TestingSession() as db:
        owner = User(
            username="review_owner",
            password_hash="test_hash",
            role="owner",
            is_active=True,
        )

        operator = User(
            username="review_operator",
            password_hash="test_hash",
            role="operator",
            is_active=True,
        )

        vehicle = Vehicle(
            vehicle_number="TEST-REVIEW-01",
            current_odometer=44000,
            is_active=True,
        )

        pump = PetrolPump(
            name="Review Test Pump",
            latitude=23.2599,
            longitude=77.4126,
            radius_meters=100,
            is_active=True,
        )

        db.add_all([owner, operator, vehicle, pump])
        db.commit()

        owner_id = owner.id
        operator_id = operator.id
        vehicle_id = vehicle.id
        pump_id = pump.id

    def get_headers(user_id, role):
        token = create_access_token(
            subject=user_id,
            role=role,
        )

        return {"Authorization": f"Bearer {token}"}

    owner_headers = get_headers(owner_id, "owner")
    operator_headers = get_headers(operator_id, "operator")

    payload = {
        "vehicle_id": vehicle_id,
        "petrol_pump_id": pump_id,
        "driver_name": "Test Driver",
        "gps_verification_token": get_gps_token(client, operator_headers, pump_id),
        "latitude": 23.2599,
        "longitude": 77.4126,
        "accuracy_m": 10,
    }

    def submit_next():
        res = client.post(
            "/api/fuel-entries/",
            headers=operator_headers,
            json={
                **payload,
                "photos": seed_three_photos(
                    client, operator_headers, pump_id, payload["gps_verification_token"]
                ),
            },
        )
        assert res.status_code == 201, res.text
        return res.json()

    first = submit_next()
    assert first["mileage_kmpl"] == 20.0

    second = submit_next()
    assert second["mileage_kmpl"] == 10.0

    review_url = f"/api/fuel-entries/{second['id']}/verify"

    # Operator cannot approve fuel entries.
    response = client.patch(
        review_url,
        headers=operator_headers,
        json={"status": "APPROVED"},
    )

    assert response.status_code == 403

    # Rejection without reason must fail.
    response = client.patch(
        review_url,
        headers=owner_headers,
        json={"status": "REJECTED"},
    )

    assert response.status_code == 400

    # Owner rejects incorrect entry.
    response = client.patch(
        review_url,
        headers=owner_headers,
        json={
            "status": "REJECTED",
            "rejection_reason": "Incorrect fuel entry",
        },
    )

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "REJECTED"

    # Repeated review must fail.
    response = client.patch(
        review_url,
        headers=owner_headers,
        json={"status": "APPROVED"},
    )

    assert response.status_code == 409

    # Submitting a replacement entry after rejection uses 45000 as baseline: (45600 - 45000) / 80 = 7.5
    third = submit_next()
    assert third["mileage_kmpl"] == 7.5

    # Verify entry details show recalculated mileage.
    response = client.get(
        f"/api/fuel-entries/{third['id']}",
        headers=owner_headers,
    )

    assert response.status_code == 200
    assert response.json()["mileage_kmpl"] == 7.5

    # Owner approves the final entry.
    response = client.patch(
        f"/api/fuel-entries/{third['id']}/verify",
        headers=owner_headers,
        json={"status": "APPROVED"},
    )

    assert response.status_code == 200
    assert response.json()["status"] == "APPROVED"
