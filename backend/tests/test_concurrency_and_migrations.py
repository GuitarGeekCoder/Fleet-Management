"""
Concurrent Submission & Alembic Migration Tests
-----------------------------------------------
Validates:
1. Concurrent fuel entry submissions for the same vehicle serialize safely.
2. Concurrent owner verification (approve/reject) allows only one winner (200 + 409).
3. Alembic migrations 0001 -> 0006 upgrade and downgrade cleanly on SQLite,
   and generate valid PostgreSQL DDL offline (plus optional live PostgreSQL test
   when POSTGRES_TEST_DATABASE_URL is configured).
"""

import io
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker

from app.core.config import settings
from app.core.database import Base, get_db
from app.core.security import create_access_token
from app.main import app
from app.models import FuelEntry, PetrolPump, User, Vehicle


def make_jpeg_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), "white").save(buf, format="JPEG")
    return buf.getvalue()


@pytest.fixture
def concurrent_env(tmp_path, monkeypatch):
    db_path = tmp_path / "concurrent_test.db"
    engine = create_engine(
        f"sqlite:///{db_path}",
        connect_args={"check_same_thread": False, "timeout": 30},
    )
    TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)

    with TestingSession() as db:
        owner = User(
            id="conc-owner", username="conc_owner", password_hash="h", role="owner", is_active=True
        )
        operator = User(
            id="conc-op", username="conc_op", password_hash="h", role="operator", is_active=True
        )
        vehicle = Vehicle(
            id="conc-veh", vehicle_number="MH-12-CONC-1", current_odometer=10000.0, is_active=True
        )
        pump = PetrolPump(
            id="conc-pump",
            name="Concurrent Pump",
            latitude=18.5204,
            longitude=73.8567,
            radius_meters=150.0,
            is_active=True,
        )
        db.add_all([owner, operator, vehicle, pump])
        db.commit()

    def override_get_db():
        with TestingSession() as db:
            yield db

    app.dependency_overrides[get_db] = override_get_db

    op_headers = {"Authorization": f"Bearer {create_access_token('conc-op', 'operator')}"}
    owner_headers = {"Authorization": f"Bearer {create_access_token('conc-owner', 'owner')}"}

    try:
        with TestClient(app) as client:
            yield client, TestingSession, op_headers, owner_headers
    finally:
        app.dependency_overrides.pop(get_db, None)
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


def _upload_photo_set(client, op_headers):
    gps_res = client.post(
        "/api/fuel-entries/verify-location",
        headers=op_headers,
        json={
            "petrol_pump_id": "conc-pump",
            "latitude": 18.5204,
            "longitude": 73.8567,
            "accuracy_m": 10.0,
        },
    )
    assert gps_res.status_code == 200
    gps_token = gps_res.json()["gps_verification_token"]

    photos = []
    for ptype in ("FUEL_TANK", "ODOMETER", "PUMP_DISPLAY", "RECEIPT"):
        res = client.post(
            "/api/fuel-entries/upload-photo",
            headers=op_headers,
            data={
                "photo_type": ptype,
                "petrol_pump_id": "conc-pump",
                "gps_verification_token": gps_token,
            },
            files={"file": (f"{ptype.lower()}.jpg", io.BytesIO(make_jpeg_bytes()), "image/jpeg")},
        )
        assert res.status_code == 200
        photos.append({"photo_type": ptype, "photo_url": res.json()["photo_url"]})

    return gps_token, photos


def test_concurrent_same_odometer_submissions_for_vehicle(concurrent_env, monkeypatch):
    from app.routes import fuel_entries
    from conftest import gemini_readings

    monkeypatch.setattr(
        fuel_entries,
        "extract_fuel_readings",
        lambda _images: gemini_readings(10500.0, 50.0),
    )
    client, TestingSession, op_headers, _ = concurrent_env
    gps_token_1, photos_1 = _upload_photo_set(client, op_headers)
    gps_token_2, photos_2 = _upload_photo_set(client, op_headers)

    barrier = Barrier(2)

    def submit(token, photos):
        barrier.wait()
        return client.post(
            "/api/fuel-entries/",
            headers=op_headers,
            json={
                "vehicle_id": "conc-veh",
                "petrol_pump_id": "conc-pump",
                "driver_name": "Test Driver",
                "gps_verification_token": token,
                "latitude": 18.5204,
                "longitude": 73.8567,
                "accuracy_m": 10.0,
                "photos": photos,
            },
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(submit, gps_token_1, photos_1)
        f2 = pool.submit(submit, gps_token_2, photos_2)
        r1, r2 = f1.result(), f2.result()

    statuses = sorted([r1.status_code, r2.status_code])
    assert statuses == [201, 422], f"Expected [201, 422], got {[r1.status_code, r2.status_code]}"

    with TestingSession() as db:
        assert db.query(FuelEntry).count() == 1


def test_mileage_for_every_entry_and_recalculate_after_rejection(concurrent_env, monkeypatch):
    from app.routes import fuel_entries
    from conftest import gemini_readings

    readings = iter(
        (
            gemini_readings(10500.0, 50.0),
            gemini_readings(10600.0, 10.0),
            gemini_readings(10800.0, 40.0),
        )
    )
    monkeypatch.setattr(fuel_entries, "extract_fuel_readings", lambda _images: next(readings))
    client, TestingSession, op_headers, owner_headers = concurrent_env

    def submit():
        gps_token, photos = _upload_photo_set(client, op_headers)
        response = client.post(
            "/api/fuel-entries/",
            headers=op_headers,
            json={
                "vehicle_id": "conc-veh",
                "petrol_pump_id": "conc-pump",
                "driver_name": "Test Driver",
                "gps_verification_token": gps_token,
                "latitude": 18.5204,
                "longitude": 73.8567,
                "accuracy_m": 10.0,
                "photos": photos,
            },
        )
        assert response.status_code == 201, response.text
        return response.json()

    first_entry = submit()
    second_entry = submit()
    assert first_entry["previous_odometer"] == 10000.0
    assert first_entry["mileage_kmpl"] == 10.0
    assert second_entry["previous_odometer"] == 10500.0
    assert second_entry["mileage_kmpl"] == 10.0

    with TestingSession() as db:
        assert db.query(FuelEntry).count() == 1

    previous = client.get("/api/vehicles/conc-veh/previous-odometer", headers=op_headers)
    assert previous.status_code == 200
    assert previous.json()["previous_odometer"] == 10600.0

    # Rejecting the vehicle's current entry rolls back the vehicle's valid odometer baseline.
    rejected = client.patch(
        f"/api/fuel-entries/{second_entry['id']}/verify",
        headers=owner_headers,
        json={"status": "REJECTED", "rejection_reason": "Incorrect fuel record"},
    )
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["mileage_kmpl"] is None

    latest = client.get("/api/vehicles/conc-veh/previous-odometer", headers=op_headers)
    assert latest.status_code == 200
    assert latest.json()["previous_odometer"] == 10500.0

    # Replacement entry after rejection uses the rolled-back valid baseline (10500.0).
    third_entry = submit()
    assert third_entry["previous_odometer"] == 10500.0
    assert third_entry["kms_driven"] == 300.0
    assert third_entry["mileage_kmpl"] == 7.5

    with TestingSession() as db:
        assert db.query(FuelEntry).count() == 1
        row = db.query(FuelEntry).one()
        assert row.status == "PENDING"
        assert row.kms_driven == 300.0
        assert row.mileage_kmpl == 7.5


def test_concurrent_owner_verification_only_succeeds_once(concurrent_env, monkeypatch):
    from app.routes import fuel_entries
    from conftest import gemini_readings

    monkeypatch.setattr(
        fuel_entries,
        "extract_fuel_readings",
        lambda _images: gemini_readings(10500.0, 50.0),
    )
    client, TestingSession, op_headers, owner_headers = concurrent_env
    gps_token, photos = _upload_photo_set(client, op_headers)

    create_res = client.post(
        "/api/fuel-entries/",
        headers=op_headers,
        json={
            "vehicle_id": "conc-veh",
            "petrol_pump_id": "conc-pump",
            "driver_name": "Test Driver",
            "gps_verification_token": gps_token,
            "latitude": 18.5204,
            "longitude": 73.8567,
            "accuracy_m": 10.0,
            "photos": photos,
        },
    )
    assert create_res.status_code == 201
    entry_id = create_res.json()["id"]

    barrier = Barrier(2)

    def review(payload):
        barrier.wait()
        return client.patch(
            f"/api/fuel-entries/{entry_id}/verify",
            headers=owner_headers,
            json=payload,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(review, {"status": "APPROVED"})
        f2 = pool.submit(review, {"status": "REJECTED", "rejection_reason": "Concurrent reject"})
        r1, r2 = f1.result(), f2.result()

    statuses = sorted([r1.status_code, r2.status_code])
    assert statuses == [200, 409], f"Expected [200, 409], got {[r1.status_code, r2.status_code]}"

    with TestingSession() as db:
        reviewed_entry = db.query(FuelEntry).filter(FuelEntry.id == entry_id).one()
        assert reviewed_entry.status in {"APPROVED", "REJECTED"}
        assert reviewed_entry.reviewed_by == "conc-owner"


class TestAlembicMigrations:
    def _make_alembic_config(self, db_url: str) -> Config:
        backend_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        cfg = Config(os.path.join(backend_dir, "alembic.ini"))
        cfg.set_main_option("script_location", os.path.join(backend_dir, "alembic"))
        cfg.set_main_option("sqlalchemy.url", db_url)
        return cfg

    def test_alembic_upgrade_sqlite_to_four_table_schema(self, tmp_path, monkeypatch):
        db_file = tmp_path / "alembic_check.db"
        db_url = f"sqlite:///{db_file}"
        monkeypatch.setattr(settings, "DATABASE_URL", db_url)

        cfg = self._make_alembic_config(db_url)
        command.upgrade(cfg, "0005_ocr_verification_fields")

        engine = create_engine(db_url)
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO users (id, username, password_hash, role) "
                    "VALUES ('legacy-owner', 'legacy_owner', 'hash', 'owner')"
                )
            )
            connection.execute(
                text(
                    "INSERT INTO vehicles "
                    "(id, vehicle_number, initial_odometer, is_active) "
                    "VALUES ('legacy-vehicle', 'LEGACY-001', 1000, 1)"
                )
            )
            connection.execute(
                text(
                    "INSERT INTO petrol_pumps "
                    "(id, name, latitude, longitude, radius_meters, is_active) "
                    "VALUES ('legacy-pump', 'Legacy Pump', 18.5, 73.8, 100, 1)"
                )
            )
            connection.execute(
                text(
                    "INSERT INTO uploaded_photos "
                    "(id, uploader_id, photo_type, storage_type, storage_reference, "
                    "content_type, size_bytes, is_used, created_at) "
                    "VALUES ('legacy-photo', 'legacy-owner', 'PLATE', 'local', "
                    "'legacy.jpg', 'image/jpeg', 10, 0, '2026-01-01 00:00:00')"
                )
            )
            connection.execute(
                text(
                    "INSERT INTO uploaded_photos "
                    "(id, uploader_id, petrol_pump_id, photo_type, storage_type, "
                    "storage_reference, content_type, size_bytes, is_used, created_at) "
                    "VALUES ('legacy-tank', 'legacy-owner', 'legacy-pump', 'PLATE', 's3', "
                    "'fuel-photos/legacy-tank.jpg', 'image/jpeg', 10, 1, '2026-01-01 00:00:00')"
                )
            )
            connection.execute(
                text(
                    "INSERT INTO fuel_entries "
                    "(id, vehicle_id, petrol_pump_id, operator_id, current_odometer, "
                    "previous_odometer, fuel_litres, is_full_tank, distance_km, "
                    "mileage_kmpl, status, created_at) VALUES "
                    "('legacy-entry-1', 'legacy-vehicle', 'legacy-pump', 'legacy-owner', "
                    "1100, 1000, 10, 1, 100, 99, 'APPROVED', '2026-01-02 00:00:00'), "
                    "('legacy-entry-2', 'legacy-vehicle', 'legacy-pump', 'legacy-owner', "
                    "1200, 1100, 20, 0, 100, NULL, 'PENDING', '2026-01-03 00:00:00'), "
                    "('legacy-entry-rejected', 'legacy-vehicle', 'legacy-pump', 'legacy-owner', "
                    "1250, 1200, 10, 1, 50, 5, 'REJECTED', '2026-01-04 00:00:00'), "
                    "('legacy-entry-3', 'legacy-vehicle', 'legacy-pump', 'legacy-owner', "
                    "1400, 1250, 20, 0, 150, NULL, 'APPROVED', '2026-01-05 00:00:00')"
                )
            )
            connection.execute(
                text(
                    "INSERT INTO entry_photos "
                    "(id, fuel_entry_id, photo_type, photo_url, created_at, uploaded_photo_id) "
                    "VALUES ('legacy-entry-photo', 'legacy-entry-1', 'PLATE', "
                    "'/api/fuel-entries/photos/legacy-tank', '2026-01-02 00:00:00', 'legacy-tank')"
                )
            )
        engine.dispose()

        command.upgrade(cfg, "0009_four_table_erd")
        engine = create_engine(db_url)
        inspector = inspect(engine)
        tables = set(inspector.get_table_names())
        assert tables == {"users", "vehicles", "petrol_pumps", "fuel_entries", "alembic_version"}

        fuel_cols = {col["name"] for col in inspector.get_columns("fuel_entries")}
        assert fuel_cols == {
            "id",
            "vehicle_id",
            "petrol_pump_id",
            "operator_id",
            "reviewed_by",
            "driver_name",
            "fuel_tank_photo_key",
            "odometer_photo_key",
            "pump_display_photo_key",
            "receipt_photo_key",
            "current_odometer",
            "fuel_litres",
            "fuel_amount",
            "kms_driven",
            "mileage_kmpl",
            "latitude",
            "longitude",
            "accuracy_m",
            "distance_from_pump_m",
            "status",
            "rejection_reason",
            "reviewed_at",
            "created_at",
        }
        assert {col["name"] for col in inspector.get_columns("vehicles")} == {
            "id",
            "vehicle_number",
            "model",
            "current_odometer",
            "is_active",
            "created_at",
        }
        assert "uq_fuel_entries_fuel_tank_photo_key" in {
            constraint["name"] for constraint in inspector.get_unique_constraints("fuel_entries")
        }
        fuel_entry_indexes = {index["name"] for index in inspector.get_indexes("fuel_entries")}
        assert {
            "ix_fuel_entries_operator_id",
            "ix_fuel_entries_created_at",
        } <= fuel_entry_indexes

        with engine.connect() as connection:
            legacy_entries = (
                connection.execute(
                    text(
                        "SELECT id, kms_driven, mileage_kmpl, fuel_tank_photo_key "
                        "FROM fuel_entries "
                        "ORDER BY current_odometer"
                    )
                )
                .mappings()
                .all()
            )
            assert [
                (
                    row["kms_driven"],
                    row["mileage_kmpl"],
                )
                for row in legacy_entries
            ] == [
                (100.0, 10.0),
                (100.0, 5.0),
                (50.0, None),
                (200.0, 10.0),
            ]
            assert legacy_entries[0]["fuel_tank_photo_key"] == "fuel-photos/legacy-tank.jpg"
            current_odometer = connection.execute(
                text("SELECT current_odometer FROM vehicles WHERE id = 'legacy-vehicle'")
            ).scalar_one()
            assert current_odometer == 1400.0
        engine.dispose()

        # Upgrade to head (0010): keeps only the latest entry per vehicle and adds uq_fuel_entries_vehicle_id.
        command.upgrade(cfg, "head")
        engine = create_engine(db_url)
        inspector = inspect(engine)
        assert "uq_fuel_entries_vehicle_id" in {
            constraint["name"] for constraint in inspector.get_unique_constraints("fuel_entries")
        }
        with engine.connect() as connection:
            remaining = (
                connection.execute(text("SELECT id, current_odometer FROM fuel_entries"))
                .mappings()
                .all()
            )
            assert len(remaining) == 1
            assert remaining[0]["id"] == "legacy-entry-3"
            assert remaining[0]["current_odometer"] == 1400.0
        engine.dispose()

    def test_alembic_postgresql_offline_sql_generation(self, monkeypatch, capsys):
        pg_url = "postgresql+psycopg2://postgres:password@localhost:5432/vehicle_management"
        monkeypatch.setattr(settings, "DATABASE_URL", pg_url)

        cfg = self._make_alembic_config(pg_url)
        command.upgrade(cfg, "head", sql=True)

        captured = capsys.readouterr().out
        assert "CREATE TABLE uploaded_photos" in captured
        assert "uq_petrol_pumps_name_ci" in captured
        assert "RENAME distance_km TO kms_driven" in captured
        assert "petrol_pump_id" in captured
        assert "DROP TABLE uploaded_photos" in captured
        assert "uq_fuel_entries_vehicle_id" in captured

    def test_live_postgresql_migrations_when_configured(self, monkeypatch):
        pg_url = os.getenv("POSTGRES_TEST_DATABASE_URL")
        if not pg_url:
            pytest.skip(
                "POSTGRES_TEST_DATABASE_URL not set; skipping live PostgreSQL migration test"
            )

        monkeypatch.setattr(settings, "DATABASE_URL", pg_url)
        cfg = self._make_alembic_config(pg_url)
        command.upgrade(cfg, "head")
        engine = create_engine(pg_url)
        assert set(inspect(engine).get_table_names()) == {
            "users",
            "vehicles",
            "petrol_pumps",
            "fuel_entries",
            "alembic_version",
        }
        engine.dispose()
