"""One-time migration for historical local fuel-entry photos.

Run from the backend directory after configuring private S3 access:
    python -m scripts.migrate_local_photos_to_s3 --upload-dir ./uploads
"""

import argparse
import mimetypes
import uuid
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

from sqlalchemy import text

from app.core.config import settings
from app.core.database import SessionLocal
from app.services.storage import delete_image, save_image


def _legacy_file(upload_dir: Path, reference: str) -> Path:
    parts = PurePosixPath(urlsplit(reference).path.lstrip("/")).parts
    if parts and parts[0] == "uploads" and len(parts) == 2:
        filename = parts[1]
    else:
        filename = parts[0] if len(parts) == 1 else ""
    if not filename or filename in {".", ".."} or Path(filename).name != filename:
        raise ValueError(f"Unsupported historical photo reference: {reference!r}")

    path = (upload_dir / filename).resolve()
    if path.parent != upload_dir or not path.is_file():
        raise FileNotFoundError(f"Historical photo file not found: {path}")
    return path


def _upload_legacy_file(upload_dir: Path, reference: str, photo_id: str):
    source = _legacy_file(upload_dir, reference)
    suffix = source.suffix.lower() or ".jpg"
    content_type = mimetypes.guess_type(source.name)[0] or "image/jpeg"
    return save_image(
        source.read_bytes(),
        f"{photo_id}{suffix}",
        content_type,
    )


def migrate(upload_dir: Path) -> tuple[int, int]:
    upload_dir = upload_dir.resolve()
    if not upload_dir.is_dir():
        raise NotADirectoryError(f"Legacy upload directory does not exist: {upload_dir}")

    migrated_uploaded = 0
    migrated_entry_photos = 0
    db = SessionLocal()
    try:
        local_uploads = (
            db.execute(
                text(
                    """
                SELECT id, storage_reference
                FROM uploaded_photos
                WHERE storage_type != 's3'
                ORDER BY id
                """
                )
            )
            .mappings()
            .all()
        )
        for photo in local_uploads:
            saved = _upload_legacy_file(upload_dir, photo.storage_reference, photo.id)
            try:
                db.execute(
                    text(
                        """
                        UPDATE uploaded_photos
                        SET storage_type = 's3', storage_reference = :storage_reference
                        WHERE id = :id
                        """
                    ),
                    {"id": photo.id, "storage_reference": saved["storage_reference"]},
                )
                db.commit()
            except Exception:
                db.rollback()
                delete_image(saved["storage_reference"], "s3")
                raise
            migrated_uploaded += 1

        legacy_entries = (
            db.execute(
                text(
                    """
                SELECT ep.id, ep.fuel_entry_id, ep.photo_type, ep.photo_url, ep.created_at,
                       fe.operator_id, fe.petrol_pump_id
                FROM entry_photos AS ep
                JOIN fuel_entries AS fe ON fe.id = ep.fuel_entry_id
                WHERE ep.uploaded_photo_id IS NULL
                ORDER BY ep.id
                """
                )
            )
            .mappings()
            .all()
        )
        for entry_photo in legacy_entries:
            photo_id = str(uuid.uuid4())
            saved = _upload_legacy_file(upload_dir, entry_photo.photo_url, photo_id)
            photo_url = f"{settings.API_PREFIX.rstrip('/')}/fuel-entries/photos/{photo_id}"
            try:
                db.execute(
                    text(
                        """
                        INSERT INTO uploaded_photos (
                            id, uploader_id, petrol_pump_id, photo_type, storage_type,
                            storage_reference, content_type, size_bytes, is_used,
                            fuel_entry_id, used_at, created_at
                        ) VALUES (
                            :id, :uploader_id, :petrol_pump_id, :photo_type, 's3',
                            :storage_reference, :content_type, :size_bytes, :is_used,
                            :fuel_entry_id, :used_at, :created_at
                        )
                        """
                    ),
                    {
                        "id": photo_id,
                        "uploader_id": entry_photo.operator_id,
                        "petrol_pump_id": entry_photo.petrol_pump_id,
                        "photo_type": entry_photo.photo_type,
                        "storage_reference": saved["storage_reference"],
                        "content_type": saved["content_type"],
                        "size_bytes": saved["size_bytes"],
                        "is_used": True,
                        "fuel_entry_id": entry_photo.fuel_entry_id,
                        "used_at": entry_photo.created_at,
                        "created_at": datetime.now(timezone.utc),
                    },
                )
                db.execute(
                    text(
                        """
                        UPDATE entry_photos
                        SET uploaded_photo_id = :uploaded_photo_id, photo_url = :photo_url
                        WHERE id = :id
                        """
                    ),
                    {
                        "id": entry_photo.id,
                        "uploaded_photo_id": photo_id,
                        "photo_url": photo_url,
                    },
                )
                db.commit()
            except Exception:
                db.rollback()
                delete_image(saved["storage_reference"], "s3")
                raise
            migrated_entry_photos += 1
    finally:
        db.close()

    return migrated_uploaded, migrated_entry_photos


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--upload-dir",
        required=True,
        type=Path,
        help="Directory containing the existing local photo files.",
    )
    args = parser.parse_args()
    uploaded_count, entry_count = migrate(args.upload_dir)
    print(
        f"Migrated {uploaded_count} uploaded photo record(s) and "
        f"{entry_count} legacy entry photo(s) to private S3."
    )


if __name__ == "__main__":
    main()
