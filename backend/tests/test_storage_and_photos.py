"""
Photo Upload, Validation, Storage & Access Control Tests
--------------------------------------------------------
Isolated tests validating:
1. Pillow image validation (empty, corrupted, unsupported format, >5 MB rejected; JPEG/PNG/WEBP accepted).
2. S3-only storage and no local fallback on S3 failure.
3. Removal of public `/uploads` static mount (returns 404).
4. Authenticated photo retrieval (`GET /api/fuel-entries/photos/{photo_id}`):
   - Unauthenticated -> 401
   - Owner -> 200 for all entries
   - Operator -> 200 for own uploads/entries, 403 for other operators' photos
5. Fuel entry submission validation:
   - Non-existent photo -> 404
   - Unrecognized/arbitrary URL -> 400
   - Photo belonging to another operator -> 403
   - Photo type mismatch -> 400
   - Already-used photo -> 409
6. Concurrent reuse protection (parallel submissions referencing the same photo).
"""

import io
import os
import tempfile
import uuid
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.config import settings
from app.core.database import Base, get_db
from app.core.security import create_access_token, get_password_hash
from app.main import app
from app.models import FuelEntry, PetrolPump, User, Vehicle
from app.services.storage import (
    ImageTooLargeError,
    ImageValidationError,
    StorageError,
    _validate_s3_config,
    read_image,
    save_image,
    validate_image_bytes,
)


def make_image_bytes(fmt: str = "JPEG", size=(32, 32), color=(20, 120, 220)) -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", size, color=color)
    img.save(buf, format=fmt)
    return buf.getvalue()


def get_gps_token(client, headers):
    response = client.post(
        "/api/fuel-entries/verify-location",
        json={
            "petrol_pump_id": "pump-photo-1",
            "latitude": 18.5204,
            "longitude": 73.8567,
            "accuracy_m": 10.0,
        },
        headers=headers,
    )

    assert response.status_code == 200, response.text

    return response.json()["gps_verification_token"]


def make_upload_data(client, headers, photo_type):
    return {
        "photo_type": photo_type,
        "petrol_pump_id": "pump-photo-1",
        "gps_verification_token": get_gps_token(client, headers),
    }


@pytest.fixture
def isolated_env():
    """Creates an isolated temp SQLite database and temporary filesystem."""
    temp_dir = tempfile.TemporaryDirectory()
    db_path = os.path.join(temp_dir.name, "test_photos.db")
    upload_dir = os.path.join(temp_dir.name, "uploads")
    os.makedirs(upload_dir, exist_ok=True)

    engine = create_engine(
        f"sqlite:///{db_path}",
        connect_args={
            "check_same_thread": False,
            "timeout": 30,
        },
    )
    TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)

    with TestingSession() as db:
        op1 = User(
            id="op-photo-1",
            username="photo_op_1",
            password_hash=get_password_hash("operator123"),
            role="operator",
            full_name="Operator One",
            is_active=True,
        )
        op2 = User(
            id="op-photo-2",
            username="photo_op_2",
            password_hash=get_password_hash("operator123"),
            role="operator",
            full_name="Operator Two",
            is_active=True,
        )
        owner = User(
            id="owner-photo-1",
            username="photo_owner_1",
            password_hash=get_password_hash("owner123"),
            role="owner",
            full_name="Fleet Owner",
            is_active=True,
        )
        vehicle = Vehicle(
            id="v-photo-1",
            vehicle_number="MH-12-PH-9999",
            model="Tata Signa",
            current_odometer=10000.0,
            is_active=True,
        )
        pump = PetrolPump(
            id="pump-photo-1",
            name="Expressway HP Hub",
            latitude=18.5204,
            longitude=73.8567,
            radius_meters=150.0,
            is_active=True,
        )
        db.add_all([op1, op2, owner, vehicle, pump])
        db.commit()

    def override_get_db():
        db = TestingSession()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db

    op1_headers = {
        "Authorization": f"Bearer {create_access_token(subject='op-photo-1', role='operator')}"
    }
    op2_headers = {
        "Authorization": f"Bearer {create_access_token(subject='op-photo-2', role='operator')}"
    }
    owner_headers = {
        "Authorization": f"Bearer {create_access_token(subject='owner-photo-1', role='owner')}"
    }

    with TestClient(app) as client:
        yield {
            "client": client,
            "Session": TestingSession,
            "upload_dir": upload_dir,
            "op1_headers": op1_headers,
            "op2_headers": op2_headers,
            "owner_headers": owner_headers,
        }

    app.dependency_overrides.pop(get_db, None)
    Base.metadata.drop_all(bind=engine)
    engine.dispose()
    temp_dir.cleanup()


class TestImageValidationUnit:
    def test_valid_jpeg_png_webp(self):
        for fmt, expected_ext, expected_mime in [
            ("JPEG", ".jpg", "image/jpeg"),
            ("PNG", ".png", "image/png"),
            ("WEBP", ".webp", "image/webp"),
        ]:
            ext, mime = validate_image_bytes(make_image_bytes(fmt))
            assert ext == expected_ext
            assert mime == expected_mime

    def test_rejects_empty_bytes(self):
        with pytest.raises(ImageValidationError, match="empty"):
            validate_image_bytes(b"")

    def test_rejects_corrupted_or_spoofed_bytes(self):
        with pytest.raises(ImageValidationError):
            validate_image_bytes(b"\xff\xd8\xff\xe0not-a-real-jpeg")

    def test_rejects_unsupported_image_format_gif(self):
        gif_bytes = make_image_bytes("GIF")
        with pytest.raises(ImageValidationError, match="Unsupported image format"):
            validate_image_bytes(gif_bytes)

    def test_rejects_oversized_image_over_5mb(self):
        too_big = b"x" * (5 * 1024 * 1024 + 1)
        with pytest.raises(ImageTooLargeError, match="5 MB"):
            validate_image_bytes(too_big)


class TestStorageBackendBehavior:
    def test_storage_always_uses_private_s3(self, isolated_env):
        img = make_image_bytes("JPEG")
        res = save_image(img, "s3_test.jpg", "image/jpeg")
        assert res["storage_type"] == "s3"
        assert res["storage_reference"] == "fuel-photos/s3_test.jpg"
        assert read_image(res["storage_reference"], "s3") == img
        assert not os.path.exists(os.path.join(isolated_env["upload_dir"], "s3_test.jpg"))

    def test_s3_failure_does_not_fallback_to_local(self, isolated_env):
        mock_s3 = MagicMock()
        mock_s3.put_object.side_effect = RuntimeError("S3 unavailable")

        with (
            patch.object(settings, "AWS_ACCESS_KEY_ID", "test-key"),
            patch.object(settings, "AWS_SECRET_ACCESS_KEY", "test-secret"),
            patch.object(settings, "S3_BUCKET_NAME", "test-bucket"),
            patch("app.services.storage.get_s3_client", return_value=mock_s3),
        ):
            with pytest.raises(StorageError, match="Failed to store photo in S3"):
                save_image(make_image_bytes("JPEG"), "no_fallback.jpg", "image/jpeg")

        # Confirm nothing was written to local disk
        assert not os.path.exists(os.path.join(isolated_env["upload_dir"], "no_fallback.jpg"))

    def test_missing_bucket_raises_storage_error(self, isolated_env):
        with patch.object(settings, "S3_BUCKET_NAME", ""):
            with pytest.raises(StorageError, match="S3_BUCKET_NAME"):
                _validate_s3_config()

    def test_s3_upload_and_read_success(self, isolated_env):
        img = make_image_bytes("PNG")
        mock_body = MagicMock()
        mock_body.read.return_value = img
        mock_s3 = MagicMock()
        mock_s3.get_object.return_value = {"Body": mock_body}

        with (
            patch.object(settings, "AWS_ACCESS_KEY_ID", "test-key"),
            patch.object(settings, "AWS_SECRET_ACCESS_KEY", "test-secret"),
            patch.object(settings, "S3_BUCKET_NAME", "test-bucket"),
            patch("app.services.storage.get_s3_client", return_value=mock_s3),
        ):
            saved = save_image(img, "s3_fuel_tank.png", "image/png")
            assert saved["storage_type"] == "s3"
            assert saved["storage_reference"] == "fuel-photos/s3_fuel_tank.png"
            fetched = read_image(saved["storage_reference"], "s3")
            assert fetched == img
            mock_s3.put_object.assert_called_once()
            mock_s3.get_object.assert_called_once()

    def test_legacy_local_photo_is_never_read(self):
        with pytest.raises(StorageError, match="must be migrated"):
            read_image("legacy.jpg", "local")


class TestPhotoUploadAndRetrievalAPI:
    def test_public_uploads_mount_is_disabled(self, isolated_env):
        client = isolated_env["client"]
        res = client.post(
            "/api/fuel-entries/upload-photo",
            data=make_upload_data(client, isolated_env["op1_headers"], "FUEL_TANK"),
            files={"file": ("fuel_tank.jpg", io.BytesIO(make_image_bytes("JPEG")), "image/jpeg")},
            headers=isolated_env["op1_headers"],
        )
        assert res.status_code == 200
        # Public /uploads/<filename> must return 404
        photo_id = res.json()["photo_id"]
        assert client.get(f"/uploads/{photo_id}.jpg").status_code == 404

    def test_upload_validations_over_http(self, isolated_env):
        client = isolated_env["client"]
        headers = isolated_env["op1_headers"]

        # Unauthenticated -> 401
        assert (
            client.post(
                "/api/fuel-entries/upload-photo",
                data=make_upload_data(client, headers, "FUEL_TANK"),
                files={
                    "file": ("fuel_tank.jpg", io.BytesIO(make_image_bytes("JPEG")), "image/jpeg")
                },
            ).status_code
            == 401
        )

        # Invalid photo_type -> 400
        assert (
            client.post(
                "/api/fuel-entries/upload-photo",
                data=make_upload_data(client, headers, "SELFIE"),
                files={
                    "file": ("fuel_tank.jpg", io.BytesIO(make_image_bytes("JPEG")), "image/jpeg")
                },
                headers=headers,
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/api/fuel-entries/upload-photo",
                data=make_upload_data(client, headers, "PLATE"),
                files={"file": ("plate.jpg", io.BytesIO(make_image_bytes("JPEG")), "image/jpeg")},
                headers=headers,
            ).status_code
            == 400
        )

        # Empty file -> 400
        assert (
            client.post(
                "/api/fuel-entries/upload-photo",
                data=make_upload_data(client, headers, "FUEL_TANK"),
                files={"file": ("empty.jpg", io.BytesIO(b""), "image/jpeg")},
                headers=headers,
            ).status_code
            == 400
        )

        # Spoofed/corrupted file -> 400
        assert (
            client.post(
                "/api/fuel-entries/upload-photo",
                data=make_upload_data(client, headers, "FUEL_TANK"),
                files={"file": ("fake.jpg", io.BytesIO(b"not really an image"), "image/jpeg")},
                headers=headers,
            ).status_code
            == 400
        )

        # Oversized > 5 MB -> 413
        # Oversized > 5 MB -> 413
        oversized = io.BytesIO(b"\xff\xd8\xff\xe0" + b"0" * (5 * 1024 * 1024))

        assert (
            client.post(
                "/api/fuel-entries/upload-photo",
                data=make_upload_data(client, headers, "FUEL_TANK"),
                files={"file": ("big.jpg", oversized, "image/jpeg")},
                headers=headers,
            ).status_code
            == 413
        )

    def test_authenticated_photo_retrieval_rbac(self, isolated_env):
        client = isolated_env["client"]
        img_bytes = make_image_bytes("PNG")

        up_res = client.post(
            "/api/fuel-entries/upload-photo",
            data=make_upload_data(client, isolated_env["op1_headers"], "FUEL_TANK"),
            files={"file": ("fuel_tank.png", io.BytesIO(img_bytes), "image/png")},
            headers=isolated_env["op1_headers"],
        )
        assert up_res.status_code == 200
        photo_url = up_res.json()["photo_url"]

        # Unauthenticated -> 401
        assert client.get(photo_url).status_code == 401

        # Other operator -> 403
        assert client.get(photo_url, headers=isolated_env["op2_headers"]).status_code == 403

        # Uploader operator -> 200
        op1_res = client.get(photo_url, headers=isolated_env["op1_headers"])
        assert op1_res.status_code == 200
        assert op1_res.json()["url"].startswith("https://private-s3.test/")

        # Unlinked uploads are not visible to owners until attached to an entry.
        owner_res = client.get(photo_url, headers=isolated_env["owner_headers"])
        assert owner_res.status_code == 404


class TestFuelEntryPhotoValidationAndConcurrency:
    def _upload_three(self, client, headers):
        uploaded = {}
        for ptype in ("FUEL_TANK", "ODOMETER", "PUMP_DISPLAY", "RECEIPT"):
            res = client.post(
                "/api/fuel-entries/upload-photo",
                data=make_upload_data(client, headers, ptype),
                files={
                    "file": (
                        f"{ptype.lower()}.jpg",
                        io.BytesIO(make_image_bytes("JPEG")),
                        "image/jpeg",
                    )
                },
                headers=headers,
            )
            assert res.status_code == 200, res.text
            uploaded[ptype] = res.json()
        return uploaded

    def test_submission_validates_existence_ownership_type_and_reuse(
        self, isolated_env, monkeypatch
    ):
        from app.routes import fuel_entries
        from conftest import gemini_readings

        client = isolated_env["client"]
        op1_headers = isolated_env["op1_headers"]
        op2_headers = isolated_env["op2_headers"]

        op1_photos = self._upload_three(client, op1_headers)
        op2_photos = self._upload_three(client, op2_headers)

        base_payload = {
            "vehicle_id": "v-photo-1",
            "petrol_pump_id": "pump-photo-1",
            "driver_name": "Test Driver",
            "gps_verification_token": get_gps_token(client, op1_headers),
            "latitude": 18.5204,
            "longitude": 73.8567,
            "accuracy_m": 10.0,
        }

        # 1. Arbitrary/legacy /uploads path rejected -> 400
        res_arbitrary = client.post(
            "/api/fuel-entries/",
            json={
                **base_payload,
                "photos": [
                    {"photo_type": "FUEL_TANK", "photo_url": "/uploads/fake1.jpg"},
                    {"photo_type": "ODOMETER", "photo_url": "/uploads/fake2.jpg"},
                    {"photo_type": "PUMP_DISPLAY", "photo_url": "/uploads/fake4.jpg"},
                    {"photo_type": "RECEIPT", "photo_url": "/uploads/fake3.jpg"},
                ],
            },
            headers=op1_headers,
        )
        assert res_arbitrary.status_code == 400

        # 2. Non-existent photo ID -> 404
        missing_photo_id = f"op-photo-1--pump-photo-1--FUEL_TANK--{uuid.uuid4()}.jpg"
        res_missing = client.post(
            "/api/fuel-entries/",
            json={
                **base_payload,
                "photos": [
                    {
                        "photo_type": "FUEL_TANK",
                        "photo_id": missing_photo_id,
                    },
                    {"photo_type": "ODOMETER", "photo_id": op1_photos["ODOMETER"]["photo_id"]},
                    {
                        "photo_type": "PUMP_DISPLAY",
                        "photo_id": op1_photos["PUMP_DISPLAY"]["photo_id"],
                    },
                    {"photo_type": "RECEIPT", "photo_id": op1_photos["RECEIPT"]["photo_id"]},
                ],
            },
            headers=op1_headers,
        )
        assert res_missing.status_code == 404

        # 3. Photo belonging to another operator -> 403
        res_foreign = client.post(
            "/api/fuel-entries/",
            json={
                **base_payload,
                "photos": [
                    {"photo_type": "FUEL_TANK", "photo_id": op2_photos["FUEL_TANK"]["photo_id"]},
                    {"photo_type": "ODOMETER", "photo_id": op1_photos["ODOMETER"]["photo_id"]},
                    {
                        "photo_type": "PUMP_DISPLAY",
                        "photo_id": op1_photos["PUMP_DISPLAY"]["photo_id"],
                    },
                    {"photo_type": "RECEIPT", "photo_id": op1_photos["RECEIPT"]["photo_id"]},
                ],
            },
            headers=op1_headers,
        )
        assert res_foreign.status_code == 403

        # 4. Photo type mismatch -> 400
        res_mismatch = client.post(
            "/api/fuel-entries/",
            json={
                **base_payload,
                "photos": [
                    {"photo_type": "FUEL_TANK", "photo_id": op1_photos["ODOMETER"]["photo_id"]},
                    {"photo_type": "ODOMETER", "photo_id": op1_photos["FUEL_TANK"]["photo_id"]},
                    {
                        "photo_type": "PUMP_DISPLAY",
                        "photo_id": op1_photos["PUMP_DISPLAY"]["photo_id"],
                    },
                    {"photo_type": "RECEIPT", "photo_id": op1_photos["RECEIPT"]["photo_id"]},
                ],
            },
            headers=op1_headers,
        )
        assert res_mismatch.status_code == 400

        # 5. Valid submission -> 201
        monkeypatch.setattr(
            fuel_entries,
            "extract_fuel_readings",
            lambda _images: gemini_readings(10500.0, 50.0),
        )
        valid_payload = {
            **base_payload,
            "photos": [
                {"photo_type": "FUEL_TANK", "photo_id": op1_photos["FUEL_TANK"]["photo_id"]},
                {"photo_type": "ODOMETER", "photo_id": op1_photos["ODOMETER"]["photo_id"]},
                {
                    "photo_type": "PUMP_DISPLAY",
                    "photo_id": op1_photos["PUMP_DISPLAY"]["photo_id"],
                },
                {"photo_type": "RECEIPT", "photo_id": op1_photos["RECEIPT"]["photo_id"]},
            ],
        }
        res_ok = client.post("/api/fuel-entries/", json=valid_payload, headers=op1_headers)
        assert res_ok.status_code == 201, res_ok.text
        entry_data = res_ok.json()
        assert entry_data["photo_fuel_tank_url"] == op1_photos["FUEL_TANK"]["photo_url"]

        # Confirm the photo keys are persisted directly on the fuel entry.
        with isolated_env["Session"]() as db:
            row = db.query(FuelEntry).filter(FuelEntry.id == entry_data["id"]).one()
            assert row.fuel_tank_photo_key.endswith(op1_photos["FUEL_TANK"]["photo_id"])
            assert row.odometer_photo_key.endswith(op1_photos["ODOMETER"]["photo_id"])
            assert row.pump_display_photo_key.endswith(op1_photos["PUMP_DISPLAY"]["photo_id"])
            assert row.receipt_photo_key.endswith(op1_photos["RECEIPT"]["photo_id"])

        # 6. Reuse of already-used photo -> 409
        res_reuse = client.post(
            "/api/fuel-entries/",
            json=valid_payload,
            headers=op1_headers,
        )
        assert res_reuse.status_code == 409

        # 7. Owner can access entry photos via authenticated URL, other operator gets 403
        assert (
            client.get(
                entry_data["photo_fuel_tank_url"], headers=isolated_env["owner_headers"]
            ).status_code
            == 200
        )
        assert client.get(entry_data["photo_fuel_tank_url"], headers=op2_headers).status_code == 403

    def test_concurrent_photo_reuse_prevented(self, isolated_env, monkeypatch):
        from app.routes import fuel_entries
        from conftest import gemini_readings

        monkeypatch.setattr(
            fuel_entries,
            "extract_fuel_readings",
            lambda _images: gemini_readings(10500.0, 40.0),
        )
        client = isolated_env["client"]
        op1_headers = isolated_env["op1_headers"]
        op1_photos = self._upload_three(client, op1_headers)
        gps_token = get_gps_token(client, op1_headers)

        def submit_with_odo(odo: float):
            return client.post(
                "/api/fuel-entries/",
                json={
                    "vehicle_id": "v-photo-1",
                    "petrol_pump_id": "pump-photo-1",
                    "driver_name": "Test Driver",
                    "gps_verification_token": gps_token,
                    "latitude": 18.5204,
                    "longitude": 73.8567,
                    "accuracy_m": 10.0,
                    "photos": [
                        {
                            "photo_type": "FUEL_TANK",
                            "photo_id": op1_photos["FUEL_TANK"]["photo_id"],
                        },
                        {
                            "photo_type": "ODOMETER",
                            "photo_id": op1_photos["ODOMETER"]["photo_id"],
                        },
                        {
                            "photo_type": "PUMP_DISPLAY",
                            "photo_id": op1_photos["PUMP_DISPLAY"]["photo_id"],
                        },
                        {"photo_type": "RECEIPT", "photo_id": op1_photos["RECEIPT"]["photo_id"]},
                    ],
                },
                headers=op1_headers,
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(submit_with_odo, 10500.0)
            f2 = pool.submit(submit_with_odo, 10550.0)
            r1, r2 = f1.result(), f2.result()

        statuses = sorted([r1.status_code, r2.status_code])
        assert statuses == [201, 409], (
            f"Expected [201, 409], got {[r1.status_code, r2.status_code]}"
        )

        with isolated_env["Session"]() as db:
            assert db.query(FuelEntry).count() == 1
            assert len(db.query(FuelEntry).one().fuel_tank_photo_key) > 0
            row = db.query(FuelEntry).one()
            # Losing concurrent submission must NOT delete the winning entry's S3 photos.
            for key in (
                row.fuel_tank_photo_key,
                row.odometer_photo_key,
                row.pump_display_photo_key,
                row.receipt_photo_key,
            ):
                assert read_image(key, "s3")

    def test_replacing_vehicle_entry_deletes_old_s3_photos_and_hides_old_entry(
        self, isolated_env, monkeypatch
    ):
        from app.routes import fuel_entries
        from app.services.storage import PhotoNotFoundError
        from conftest import gemini_readings

        readings = iter(
            (
                gemini_readings(10500.0, 50.0),
                gemini_readings(11000.0, 40.0),
            )
        )
        monkeypatch.setattr(fuel_entries, "extract_fuel_readings", lambda _images: next(readings))

        client = isolated_env["client"]
        op1_headers = isolated_env["op1_headers"]
        op2_headers = isolated_env["op2_headers"]
        owner_headers = isolated_env["owner_headers"]

        first_photos = self._upload_three(client, op1_headers)
        res1 = client.post(
            "/api/fuel-entries/",
            json={
                "vehicle_id": "v-photo-1",
                "petrol_pump_id": "pump-photo-1",
                "driver_name": "Driver One",
                "gps_verification_token": get_gps_token(client, op1_headers),
                "latitude": 18.5204,
                "longitude": 73.8567,
                "accuracy_m": 10.0,
                "photos": [
                    {"photo_type": ptype, "photo_id": first_photos[ptype]["photo_id"]}
                    for ptype in ("FUEL_TANK", "ODOMETER", "PUMP_DISPLAY", "RECEIPT")
                ],
            },
            headers=op1_headers,
        )
        assert res1.status_code == 201, res1.text
        first_entry = res1.json()

        # Approve first entry, then submit a new entry from operator 2 for the same vehicle.
        assert (
            client.patch(
                f"/api/fuel-entries/{first_entry['id']}/verify",
                json={"status": "APPROVED"},
                headers=owner_headers,
            ).status_code
            == 200
        )

        second_photos = self._upload_three(client, op2_headers)
        res2 = client.post(
            "/api/fuel-entries/",
            json={
                "vehicle_id": "v-photo-1",
                "petrol_pump_id": "pump-photo-1",
                "driver_name": "Driver Two",
                "gps_verification_token": get_gps_token(client, op2_headers),
                "latitude": 18.5204,
                "longitude": 73.8567,
                "accuracy_m": 10.0,
                "photos": [
                    {"photo_type": ptype, "photo_id": second_photos[ptype]["photo_id"]}
                    for ptype in ("FUEL_TANK", "ODOMETER", "PUMP_DISPLAY", "RECEIPT")
                ],
            },
            headers=op2_headers,
        )
        assert res2.status_code == 201, res2.text
        second_entry = res2.json()

        # Only 1 FuelEntry row exists for the vehicle and it has the new photos and reset status.
        with isolated_env["Session"]() as db:
            assert db.query(FuelEntry).count() == 1
            row = db.query(FuelEntry).one()
            assert row.status == "PENDING"
            assert row.reviewed_by is None
            assert row.driver_name == "Driver Two"
            assert (
                row.fuel_tank_photo_key == f"fuel-photos/{second_photos['FUEL_TANK']['photo_id']}"
            )

        # All 4 old S3 objects were deleted; all 4 new S3 objects exist.
        for ptype in ("FUEL_TANK", "ODOMETER", "PUMP_DISPLAY", "RECEIPT"):
            old_key = f"fuel-photos/{first_photos[ptype]['photo_id']}"
            new_key = f"fuel-photos/{second_photos[ptype]['photo_id']}"
            with pytest.raises(PhotoNotFoundError):
                read_image(old_key, "s3")
            assert read_image(new_key, "s3")

        # Owner sees only 1 entry for the vehicle; previous operator sees none.
        owner_entries = client.get("/api/fuel-entries/", headers=owner_headers).json()
        assert len(owner_entries) == 1
        assert owner_entries[0]["id"] == second_entry["id"]
        assert owner_entries[0]["driver_name"] == "Driver Two"
        assert client.get("/api/fuel-entries/", headers=op1_headers).json() == []

    def test_failed_submission_cleans_up_new_s3_photos_and_delete_endpoint_guards(
        self, isolated_env, monkeypatch
    ):
        from app.routes import fuel_entries
        from app.services.storage import PhotoNotFoundError
        from conftest import gemini_readings

        # Seed a valid entry first, then fail a second submission at odometer validation (422).
        readings = iter(
            (
                gemini_readings(10500.0, 50.0),
                gemini_readings(10400.0, 20.0),
            )
        )
        monkeypatch.setattr(fuel_entries, "extract_fuel_readings", lambda _images: next(readings))

        client = isolated_env["client"]
        op1_headers = isolated_env["op1_headers"]
        op2_headers = isolated_env["op2_headers"]

        valid_photos = self._upload_three(client, op1_headers)
        res1 = client.post(
            "/api/fuel-entries/",
            json={
                "vehicle_id": "v-photo-1",
                "petrol_pump_id": "pump-photo-1",
                "driver_name": "Driver One",
                "gps_verification_token": get_gps_token(client, op1_headers),
                "latitude": 18.5204,
                "longitude": 73.8567,
                "accuracy_m": 10.0,
                "photos": [
                    {"photo_type": ptype, "photo_id": valid_photos[ptype]["photo_id"]}
                    for ptype in ("FUEL_TANK", "ODOMETER", "PUMP_DISPLAY", "RECEIPT")
                ],
            },
            headers=op1_headers,
        )
        assert res1.status_code == 201

        failed_photos = self._upload_three(client, op1_headers)
        res_fail = client.post(
            "/api/fuel-entries/",
            json={
                "vehicle_id": "v-photo-1",
                "petrol_pump_id": "pump-photo-1",
                "driver_name": "Driver One",
                "gps_verification_token": get_gps_token(client, op1_headers),
                "latitude": 18.5204,
                "longitude": 73.8567,
                "accuracy_m": 10.0,
                "photos": [
                    {"photo_type": ptype, "photo_id": failed_photos[ptype]["photo_id"]}
                    for ptype in ("FUEL_TANK", "ODOMETER", "PUMP_DISPLAY", "RECEIPT")
                ],
            },
            headers=op1_headers,
        )
        assert res_fail.status_code == 422

        # Failed uploads are deleted from S3; committed entry's S3 photos stay intact.
        for ptype in ("FUEL_TANK", "ODOMETER", "PUMP_DISPLAY", "RECEIPT"):
            with pytest.raises(PhotoNotFoundError):
                read_image(f"fuel-photos/{failed_photos[ptype]['photo_id']}", "s3")
            assert read_image(f"fuel-photos/{valid_photos[ptype]['photo_id']}", "s3")

        # DELETE endpoint allows deleting own unused upload, blocks other operator (403) and linked photos (409).
        unused = self._upload_three(client, op1_headers)["FUEL_TANK"]["photo_id"]
        assert (
            client.delete(f"/api/fuel-entries/photos/{unused}", headers=op2_headers).status_code
            == 403
        )
        assert (
            client.delete(
                f"/api/fuel-entries/photos/{valid_photos['FUEL_TANK']['photo_id']}",
                headers=op1_headers,
            ).status_code
            == 409
        )
        assert (
            client.delete(f"/api/fuel-entries/photos/{unused}", headers=op1_headers).status_code
            == 204
        )
        with pytest.raises(PhotoNotFoundError):
            read_image(f"fuel-photos/{unused}", "s3")
