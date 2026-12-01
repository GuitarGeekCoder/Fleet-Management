"""Fuel entry submissions bypass OCR and remain pending for owner review."""

import io

import pytest
import pytesseract
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw, ImageFont
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import Base, get_db
from app.core.security import create_access_token
from app.main import app
from app.models import FuelEntry, PetrolPump, UploadedPhoto, User, Vehicle


def make_ocr_image_bytes(text: str | None = None) -> bytes:
    image = Image.new("RGB", (1400, 300), "white")
    if text:
        draw = ImageDraw.Draw(image)
        try:
            font = ImageFont.truetype("Arial.ttf", 80)
        except OSError:
            font = ImageFont.load_default(size=80)
        draw.text((50, 50), text, fill="black", font=font)
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture
def ocr_client(tmp_path, monkeypatch):
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)

    with TestingSession() as db:
        owner = User(id="ocr-owner", username="ocr_owner", password_hash="h", role="owner", is_active=True)
        operator = User(id="ocr-op", username="ocr_op", password_hash="h", role="operator", is_active=True)
        vehicle = Vehicle(id="ocr-veh", vehicle_number="MP-12-H-0497", initial_odometer=44000.0, is_active=True)
        pump = PetrolPump(
            id="ocr-pump",
            name="OCR Test Pump",
            latitude=18.5204,
            longitude=73.8567,
            radius_meters=150.0,
            is_active=True,
        )
        db.add_all([owner, operator, vehicle, pump])
        db.commit()

    def override_get_db():
        db = TestingSession()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db

    op_headers = {"Authorization": f"Bearer {create_access_token('ocr-op', 'operator')}"}
    owner_headers = {"Authorization": f"Bearer {create_access_token('ocr-owner', 'owner')}"}

    try:
        with TestClient(app) as client:
            yield client, op_headers, owner_headers, TestingSession
    finally:
        app.dependency_overrides.pop(get_db, None)
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


def _submit_with_images(
    client, op_headers, odo_value, fuel_value,
    odo_text, receipt_text,
    plate_text="MP12H0497",
    pump_text=None,
):
    if pump_text is None:
        pump_text = f"VOLUME {fuel_value:.2f} L"
    gps_res = client.post(
        "/api/fuel-entries/verify-location",
        headers=op_headers,
        json={"petrol_pump_id": "ocr-pump", "latitude": 18.5204, "longitude": 73.8567, "accuracy_m": 10.0},
    )
    assert gps_res.status_code == 200
    gps_token = gps_res.json()["gps_verification_token"]

    uploads = []
    for ptype, text in (
    ("PLATE", plate_text),
    ("ODOMETER", odo_text),
    ("PUMP_DISPLAY", pump_text),
    ("RECEIPT", receipt_text),
    ):
        up_res = client.post(
            "/api/fuel-entries/upload-photo",
            headers=op_headers,
            data={"photo_type": ptype, "petrol_pump_id": "ocr-pump", "gps_verification_token": gps_token},
            files={"file": (f"{ptype.lower()}.png", io.BytesIO(make_ocr_image_bytes(text)), "image/png")},
        )
        assert up_res.status_code == 200, up_res.text
        uploads.append({"photo_type": ptype, "photo_url": up_res.json()["photo_url"]})

    return client.post(
        "/api/fuel-entries/",
        headers=op_headers,
        json={
            "vehicle_id": "ocr-veh",
            "petrol_pump_id": "ocr-pump",
            "gps_verification_token": gps_token,
            "current_odometer": odo_value,
            "fuel_litres": fuel_value,
            "latitude": 18.5204,
            "longitude": 73.8567,
            "accuracy_m": 10.0,
            "photos": uploads,
        },
    )


def _assert_photos_attached_to_pending_entry(TestingSession, entry_id):
    with TestingSession() as db:
        assert db.query(FuelEntry).count() == 1
        uploaded = db.query(UploadedPhoto).all()
        assert len(uploaded) == 4
        assert all(photo.is_used is True for photo in uploaded)
        assert all(photo.fuel_entry_id == entry_id for photo in uploaded)


def test_submission_skips_ocr_and_owner_reviews_photos_manually(
    ocr_client,
    monkeypatch,
):
    client, op_headers, owner_headers, TestingSession = ocr_client

    def fail_if_ocr_runs(*_args, **_kwargs):
        raise AssertionError("Fuel entry submission must not run OCR")

    monkeypatch.setattr(pytesseract, "image_to_string", fail_if_ocr_runs)

    res = _submit_with_images(
        client,
        op_headers,
        odo_value=45600.0,
        fuel_value=25.50,
        odo_text="ODO 45100 KM",
        receipt_text="VOLUME 30.00 L",
        plate_text="MP12H0498",
        pump_text="VOLUME 40.00 L",
    )
    assert res.status_code == 201, res.text
    data = res.json()
    assert data["status"] == "PENDING"
    assert data["ocr_odometer_status"] is None
    assert data["ocr_fuel_status"] is None
    assert data["needs_manual_review"] is False
    assert data["ocr_notes"] is None
    assert len(data["photos"]) == 4
    _assert_photos_attached_to_pending_entry(TestingSession, data["id"])

    detail = client.get(f"/api/fuel-entries/{data['id']}", headers=owner_headers)
    assert detail.status_code == 200
    assert detail.json()["status"] == "PENDING"
    assert {photo["photo_type"] for photo in detail.json()["photos"]} == {
        "PLATE",
        "ODOMETER",
        "PUMP_DISPLAY",
        "RECEIPT",
    }

    review = client.patch(
        f"/api/fuel-entries/{data['id']}/verify",
        headers=owner_headers,
        json={
            "status": "REJECTED",
            "rejection_reason": "Manual photo review found conflicting readings.",
        },
    )
    assert review.status_code == 200, review.text
    assert review.json()["status"] == "REJECTED"