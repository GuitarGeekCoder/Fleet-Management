"""
Fuel Entry & Mileage Tracking Routes
------------------------------------
Transactional API routes managing fueling entries and authenticated photo storage:
- POST  /api/fuel-entries/upload-photo: Validate and store live evidence photos.
- GET   /api/fuel-entries/photos/{photo_id}: Authenticated photo retrieval (owner all, operator own).
- POST  /api/fuel-entries: Submit a new fueling record with automatic mileage and validated photos.
- GET   /api/fuel-entries: Query fueling logs with filters.
- GET   /api/fuel-entries/{id}: Retrieve full details of a specific fuel entry with photos.
- PATCH /api/fuel-entries/{id}/verify: Owner verification (Approve / Reject).
"""

import mimetypes
import uuid
from datetime import datetime, timezone
from pathlib import PurePosixPath
from typing import List, Optional
from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    status,
    Query,
    UploadFile,
    File,
    Form,
    Response,
)
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.enums import FuelEntryStatus, UserRole
from app.core.gemini import (
    FuelReadingValidationError,
    GeminiConfigurationError,
    GeminiRequestError,
    extract_fuel_readings,
    validate_fuel_readings,
)
from app.core.geofence import calculate_distance_m, verify_geofence
from app.core.mileage import calculate_mileage, get_previous_valid_odometer
from app.models import FuelEntry, Vehicle, PetrolPump, User
from app.routes.deps import get_current_user, get_current_operator, get_current_owner
from app.schemas.fuel_entry import (
    EntryPhotoCreate,
    FuelEntryCreate,
    FuelEntryResponse,
    FuelEntryVerify,
    UploadedPhotoResponse,
)
from app.schemas.geofence import GeofenceVerifyRequest
from app.services.storage import (
    ImageTooLargeError,
    ImageValidationError,
    PhotoNotFoundError,
    StorageError,
    delete_image,
    get_viewable_url,
    read_image,
    save_image,
    validate_image_bytes,
)
from app.core.security import (
    create_gps_verification_token,
    validate_gps_verification_token,
)

router = APIRouter()

VALID_PHOTO_TYPES = {"FUEL_TANK", "ODOMETER", "PUMP_DISPLAY", "RECEIPT"}


def _build_photo_retrieval_url(photo_id: str) -> str:
    prefix = settings.API_PREFIX.rstrip("/")
    return f"{prefix}/fuel-entries/photos/{photo_id}"


def _extract_uploaded_photo_id(photo_in: EntryPhotoCreate) -> str:
    expected_prefix = f"{settings.API_PREFIX.rstrip('/')}/fuel-entries/photos/"
    url_photo_id: Optional[str] = None

    if photo_in.photo_url is not None:
        url = photo_in.photo_url.strip()
        if not url.startswith(expected_prefix):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid photo reference. Photos must be uploaded via /api/fuel-entries/upload-photo.",
            )
        candidate = url[len(expected_prefix) :].strip("/")
        if not candidate or "/" in candidate or ".." in candidate:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid photo reference URL.",
            )
        url_photo_id = candidate

    if photo_in.photo_id is not None:
        explicit_id = photo_in.photo_id.strip()
        if url_photo_id is not None and explicit_id != url_photo_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="photo_id does not match photo_url.",
            )
        return explicit_id

    if url_photo_id is not None:
        return url_photo_id

    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail="Photo reference is required.",
    )


def _photo_key(photo_id: str) -> str:
    if not photo_id or PurePosixPath(photo_id).name != photo_id or ".." in photo_id:
        raise HTTPException(status_code=400, detail="Invalid photo reference.")
    return f"fuel-photos/{photo_id}"


def _validate_new_photo_key(photo_id: str, user_id: str, pump_id: str, photo_type: str) -> str:
    key = _photo_key(photo_id)
    owner_pump_prefix = f"{user_id}--{pump_id}--"
    if not photo_id.startswith(owner_pump_prefix):
        raise HTTPException(
            status_code=403,
            detail=(
                "Attached photos must belong to you and the verified petrol pump, "
                "with the expected type."
            ),
        )
    expected_prefix = f"{owner_pump_prefix}{photo_type}--"
    if not photo_id.startswith(expected_prefix):
        raise HTTPException(status_code=400, detail="Uploaded photo type does not match its slot.")
    suffix = photo_id[len(expected_prefix) :]
    extension = PurePosixPath(photo_id).suffix.lower()
    if extension not in {".jpg", ".png", ".webp"}:
        raise HTTPException(status_code=400, detail="Invalid photo reference.")
    try:
        uuid.UUID(suffix[: -len(extension)])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid photo reference.") from exc
    return key


@router.post(
    "/upload-photo",
    response_model=UploadedPhotoResponse,
    summary="Upload Live Camera Photo",
)
async def upload_photo(
    photo_type: str = Form(
        ..., description="Photo type: FUEL_TANK, ODOMETER, PUMP_DISPLAY, or RECEIPT"
    ),
    file: UploadFile = File(..., description="Image file to upload (JPEG, PNG, WebP; max 5 MB)"),
    petrol_pump_id: str = Form(...),
    gps_verification_token: str = Form(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_operator),
):
    """
    Validates image bytes with Pillow (rejects empty, oversized >5 MB, corrupted, or
    unsupported files), stores the image in private S3, and
    returns an uploader-, pump-, and type-bound S3 object key.
    """
    # Validate GPS verification token
    if not validate_gps_verification_token(
        token=gps_verification_token, user_id=current_user.id, pump_id=petrol_pump_id
    ):
        raise HTTPException(
            status_code=403,
            detail="Invalid or expired GPS verification. Please verify your location again.",
        )

    # Verify petrol pump is still active
    pump = (
        db.query(PetrolPump)
        .filter(PetrolPump.id == petrol_pump_id, PetrolPump.is_active.is_(True))
        .first()
    )

    if not pump:
        raise HTTPException(status_code=404, detail="Authorized petrol pump not found")
    normalized_type = photo_type.strip().upper() if photo_type else ""
    if normalized_type not in VALID_PHOTO_TYPES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Invalid photo_type. Must be one of: FUEL_TANK, ODOMETER, PUMP_DISPLAY, RECEIPT."
            ),
        )

    contents = await file.read(settings.MAX_IMAGE_SIZE_BYTES + 1)

    try:
        ext, content_type = validate_image_bytes(contents, settings.MAX_IMAGE_SIZE_BYTES)
    except ImageTooLargeError as exc:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=str(exc),
        ) from exc
    except ImageValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    photo_id = f"{current_user.id}--{pump.id}--{normalized_type}--{uuid.uuid4()}{ext}"

    try:
        saved = save_image(contents=contents, filename=photo_id, content_type=content_type)
    except StorageError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc

    return {
        "id": photo_id,
        "photo_id": photo_id,
        "photo_type": normalized_type,
        "photo_url": _build_photo_retrieval_url(photo_id),
        "storage_type": saved["storage_type"],
        "is_used": False,
        "size_bytes": saved["size_bytes"],
        "content_type": saved["content_type"],
        "created_at": datetime.now(timezone.utc),
    }


@router.get("/photos/{photo_id}", summary="Retrieve Authenticated Fuel Entry Photo")
def get_photo(
    photo_id: str,
    response: Response,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Serves a stored fuel entry photo with strict authentication and RBAC:
    - Owners can retrieve any photo.
    - Operators can retrieve only photos belonging to their own uploads/fuel entries.
    """
    key = _photo_key(photo_id)
    linked_entry = (
        db.query(FuelEntry)
        .filter(
            or_(
                FuelEntry.fuel_tank_photo_key == key,
                FuelEntry.odometer_photo_key == key,
                FuelEntry.pump_display_photo_key == key,
                FuelEntry.receipt_photo_key == key,
            )
        )
        .first()
    )
    if current_user.role == UserRole.OWNER.value:
        if linked_entry is None:
            raise HTTPException(status_code=404, detail="Photo not found")
    elif linked_entry is not None:
        if linked_entry.operator_id != current_user.id:
            raise HTTPException(
                status_code=403,
                detail="Access denied. Operators can only view their own fuel entry photos.",
            )
    elif not photo_id.startswith(f"{current_user.id}--"):
        raise HTTPException(
            status_code=403,
            detail="Access denied. Operators can only view their own uploaded photos.",
        )

    try:
        signed_url = get_viewable_url(key)
    except PhotoNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except StorageError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc)
        ) from exc

    response.headers["Cache-Control"] = "private, no-store"
    return {"url": signed_url, "expires_in": 300}


def _cleanup_unused_s3_photos(db: Session, keys: list[str]) -> None:
    """Delete S3 photo keys that are no longer referenced by any fuel entry."""
    unique_keys = [key for key in dict.fromkeys(keys) if key]
    if not unique_keys:
        return

    referenced_rows = (
        db.query(
            FuelEntry.fuel_tank_photo_key,
            FuelEntry.odometer_photo_key,
            FuelEntry.pump_display_photo_key,
            FuelEntry.receipt_photo_key,
        )
        .filter(
            or_(
                FuelEntry.fuel_tank_photo_key.in_(unique_keys),
                FuelEntry.odometer_photo_key.in_(unique_keys),
                FuelEntry.pump_display_photo_key.in_(unique_keys),
                FuelEntry.receipt_photo_key.in_(unique_keys),
            )
        )
        .all()
    )
    referenced_keys = {col for row in referenced_rows for col in row if col is not None}

    for key in unique_keys:
        if key not in referenced_keys:
            delete_image(key, "s3")


@router.delete(
    "/photos/{photo_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete Unused Uploaded Photo",
)
def delete_unused_photo(
    photo_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_operator),
):
    """Remove an operator's unsubmitted uploaded photo from S3."""
    key = _photo_key(photo_id)
    if not photo_id.startswith(f"{current_user.id}--"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied. Operators can only delete their own uploaded photos.",
        )

    linked_entry = (
        db.query(FuelEntry.id)
        .filter(
            or_(
                FuelEntry.fuel_tank_photo_key == key,
                FuelEntry.odometer_photo_key == key,
                FuelEntry.pump_display_photo_key == key,
                FuelEntry.receipt_photo_key == key,
            )
        )
        .first()
    )
    if linked_entry is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Cannot delete a photo that is attached to a fuel entry.",
        )

    delete_image(key, "s3")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/",
    response_model=FuelEntryResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Submit Fuel Entry",
)
def create_fuel_entry(
    entry_in: FuelEntryCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_operator),
):
    """
    Submits a fueling record and stores attached S3 object keys on the fuel entry.

    Business Rules:
    1. Checks vehicle exists and is active.
    2. Checks petrol pump exists and is active.
    3. Validates GPS coordinates against the authorized petrol pump geofence.
    4. Validates that current odometer > previous odometer.
    5. Calculates distance and mileage for each fuel entry.
    6. Validates all four photo keys and reads only the odometer, pump display,
       and receipt images for Gemini.
    7. Stores the photo keys and fuel entry in one database row.
    """
    # Validate prior GPS verification
    if not validate_gps_verification_token(
        token=entry_in.gps_verification_token,
        user_id=current_user.id,
        pump_id=entry_in.petrol_pump_id,
    ):
        raise HTTPException(
            status_code=403,
            detail="Invalid or expired GPS verification. Please verify your location again.",
        )
    # 1. Verify Vehicle (on SQLite, acquire write lock first so concurrent
    #    transactions serialize cleanly without snapshot-upgrade deadlocks)
    if db.bind is not None and db.bind.dialect.name == "sqlite":
        db.query(Vehicle).filter(
            Vehicle.id == entry_in.vehicle_id,
            Vehicle.is_active.is_(True),
        ).update(
            {Vehicle.is_active: Vehicle.is_active},
            synchronize_session=False,
        )

    vehicle = (
        db.query(Vehicle)
        .filter(
            Vehicle.id == entry_in.vehicle_id,
            Vehicle.is_active.is_(True),
        )
        .with_for_update()
        .first()
    )

    if not vehicle:
        raise HTTPException(
            status_code=404,
            detail="Vehicle not found or inactive",
        )

    # 2. Verify Petrol Pump
    pump = (
        db.query(PetrolPump)
        .filter(PetrolPump.id == entry_in.petrol_pump_id, PetrolPump.is_active == True)  # noqa: E712
        .first()
    )
    if not pump:
        raise HTTPException(status_code=404, detail="Authorized petrol pump not found")

    if entry_in.latitude is None or entry_in.longitude is None or entry_in.accuracy_m is None:
        raise HTTPException(
            status_code=400,
            detail="GPS latitude, longitude and accuracy are required",
        )

    is_verified = verify_geofence(
        operator_lat=entry_in.latitude,
        operator_lon=entry_in.longitude,
        pump_lat=pump.latitude,
        pump_lon=pump.longitude,
        gps_accuracy=entry_in.accuracy_m,
        radius=pump.radius_meters,
    )

    if not is_verified:
        raise HTTPException(
            status_code=403,
            detail="GPS verification failed. Please be within the authorized petrol pump radius with accurate GPS.",
        )

    distance_from_pump = calculate_distance_m(
        entry_in.latitude,
        entry_in.longitude,
        pump.latitude,
        pump.longitude,
    )

    # 5. Resolve the four uploaded S3 keys and verify their owner, pump, and type.
    resolved_items = [(p, _extract_uploaded_photo_id(p)) for p in entry_in.photos]
    resolved_ids = [item[1] for item in resolved_items]
    if len(set(resolved_ids)) != 4:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Four distinct uploaded photos are required.",
        )

    photo_keys = {}
    for photo_in, resolved_id in resolved_items:
        photo_keys[photo_in.photo_type] = _validate_new_photo_key(
            resolved_id,
            current_user.id,
            pump.id,
            photo_in.photo_type,
        )

    key_values = list(photo_keys.values())
    already_used = (
        db.query(FuelEntry)
        .filter(
            or_(
                FuelEntry.fuel_tank_photo_key.in_(key_values),
                FuelEntry.odometer_photo_key.in_(key_values),
                FuelEntry.pump_display_photo_key.in_(key_values),
                FuelEntry.receipt_photo_key.in_(key_values),
            )
        )
        .first()
    )
    if already_used:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="One or more photos have already been used in another fuel entry.",
        )

    try:
        images = {}
        for photo_type, key in photo_keys.items():
            contents = read_image(key, "s3")
            if photo_type != "FUEL_TANK":
                mime_type, _ = mimetypes.guess_type(key)
                if mime_type not in {"image/jpeg", "image/png", "image/webp"}:
                    raise StorageError(f"Unsupported image type for {photo_type} photo.")
                images[photo_type] = (contents, mime_type)
    except PhotoNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="One or more submitted photo objects were not found.",
        ) from exc
    except StorageError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Could not retrieve the submitted evidence photos.",
        ) from exc

    uploaded_keys = list(photo_keys.values())

    try:
        readings = extract_fuel_readings(images)
    except GeminiConfigurationError as exc:
        _cleanup_unused_s3_photos(db, uploaded_keys)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except GeminiRequestError as exc:
        _cleanup_unused_s3_photos(db, uploaded_keys)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc

    previous_odometer = get_previous_valid_odometer(db, vehicle)
    try:
        current_odometer, fuel_litres, fuel_amount = validate_fuel_readings(
            readings,
            previous_odometer,
        )
    except FuelReadingValidationError as exc:
        _cleanup_unused_s3_photos(db, uploaded_keys)
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc

    # 6. Mileage & Distance Computation
    kms_driven = round(current_odometer - previous_odometer, 2)
    mileage_kmpl = calculate_mileage(
        previous_odometer=previous_odometer,
        current_odometer=current_odometer,
        current_fuel_litres=fuel_litres,
    )

    # 7. Replace the vehicle's single fuel entry in-place (or insert if none exists)
    #    and remove the previous entry's S3 photos after commit.
    existing_entry = db.query(FuelEntry).filter(FuelEntry.vehicle_id == vehicle.id).first()
    old_photo_keys = (
        [
            key
            for key in (
                existing_entry.fuel_tank_photo_key,
                existing_entry.odometer_photo_key,
                existing_entry.pump_display_photo_key,
                existing_entry.receipt_photo_key,
            )
            if key
        ]
        if existing_entry is not None
        else []
    )

    if existing_entry is not None:
        existing_entry.petrol_pump_id = pump.id
        existing_entry.operator_id = current_user.id
        existing_entry.reviewed_by = None
        existing_entry.driver_name = entry_in.driver_name
        existing_entry.fuel_tank_photo_key = photo_keys["FUEL_TANK"]
        existing_entry.odometer_photo_key = photo_keys["ODOMETER"]
        existing_entry.pump_display_photo_key = photo_keys["PUMP_DISPLAY"]
        existing_entry.receipt_photo_key = photo_keys["RECEIPT"]
        existing_entry.current_odometer = current_odometer
        existing_entry.fuel_litres = fuel_litres
        existing_entry.fuel_amount = fuel_amount
        existing_entry.kms_driven = kms_driven
        existing_entry.mileage_kmpl = mileage_kmpl
        existing_entry.latitude = entry_in.latitude
        existing_entry.longitude = entry_in.longitude
        existing_entry.accuracy_m = entry_in.accuracy_m
        existing_entry.distance_from_pump_m = round(distance_from_pump, 2)
        existing_entry.status = FuelEntryStatus.PENDING.value
        existing_entry.rejection_reason = None
        existing_entry.reviewed_at = None
        existing_entry.created_at = datetime.now(timezone.utc)
        saved_entry = existing_entry
    else:
        saved_entry = FuelEntry(
            vehicle_id=vehicle.id,
            petrol_pump_id=pump.id,
            operator_id=current_user.id,
            driver_name=entry_in.driver_name,
            fuel_tank_photo_key=photo_keys["FUEL_TANK"],
            odometer_photo_key=photo_keys["ODOMETER"],
            pump_display_photo_key=photo_keys["PUMP_DISPLAY"],
            receipt_photo_key=photo_keys["RECEIPT"],
            current_odometer=current_odometer,
            fuel_litres=fuel_litres,
            fuel_amount=fuel_amount,
            kms_driven=kms_driven,
            mileage_kmpl=mileage_kmpl,
            latitude=entry_in.latitude,
            longitude=entry_in.longitude,
            accuracy_m=entry_in.accuracy_m,
            distance_from_pump_m=round(distance_from_pump, 2),
            status=FuelEntryStatus.PENDING.value,
        )
        db.add(saved_entry)

    try:
        vehicle.current_odometer = current_odometer
        db.commit()
        db.refresh(saved_entry)
    except HTTPException:
        db.rollback()
        _cleanup_unused_s3_photos(db, uploaded_keys)
        raise
    except IntegrityError as exc:
        db.rollback()
        _cleanup_unused_s3_photos(db, uploaded_keys)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="One or more photos have already been used in another fuel entry.",
        ) from exc
    except Exception:
        db.rollback()
        _cleanup_unused_s3_photos(db, uploaded_keys)
        raise

    _cleanup_unused_s3_photos(db, old_photo_keys)

    return _format_entry_response(saved_entry, vehicle, pump, current_user)


@router.get("/", response_model=List[FuelEntryResponse], summary="List Fuel Entries")
def list_fuel_entries(
    vehicle_id: Optional[str] = Query(None, description="Filter by Vehicle ID"),
    petrol_pump_id: Optional[str] = Query(None, description="Filter by Petrol Pump ID"),
    status: Optional[str] = Query(
        None,
        description=f"Filter by Status: {', '.join(entry_status.value for entry_status in FuelEntryStatus)}",
    ),
    start_date: Optional[datetime] = Query(
        None, description="Filter entries created on or after this date"
    ),
    end_date: Optional[datetime] = Query(
        None, description="Filter entries created on or before this date"
    ),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Returns fuel entries sorted by latest first, with optional filters.
    Includes authenticated retrieval URLs for the photo keys stored on each entry.
    Enforces authorization:
    - Owners can view all fuel entries.
    - Operators can view only their own fuel entries.
    """
    if start_date and end_date and start_date > end_date:
        raise HTTPException(
            status_code=400,
            detail="Invalid date range: start_date must be before or equal to end_date",
        )

    query = db.query(FuelEntry).order_by(FuelEntry.created_at.desc(), FuelEntry.id.desc())

    # RBAC: Operators can view only their own fuel entries; Owners can view all
    if current_user.role != UserRole.OWNER.value:
        query = query.filter(FuelEntry.operator_id == current_user.id)

    if vehicle_id:
        query = query.filter(FuelEntry.vehicle_id == vehicle_id)
    if petrol_pump_id:
        query = query.filter(FuelEntry.petrol_pump_id == petrol_pump_id)
    if status:
        query = query.filter(FuelEntry.status == status.upper())
    if start_date:
        query = query.filter(FuelEntry.created_at >= start_date.replace(tzinfo=None))
    if end_date:
        clean_end = end_date.replace(tzinfo=None)
        if (
            clean_end.hour == 0
            and clean_end.minute == 0
            and clean_end.second == 0
            and clean_end.microsecond == 0
        ):
            clean_end = clean_end.replace(hour=23, minute=59, second=59, microsecond=999999)
        query = query.filter(FuelEntry.created_at <= clean_end)

    entries = query.all()
    results = []
    for entry in entries:
        results.append(
            _format_entry_response(entry, entry.vehicle, entry.petrol_pump, entry.operator)
        )
    return results


@router.get("/{id}", response_model=FuelEntryResponse, summary="Get Fuel Entry Details")
def get_fuel_entry(
    id: str, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)
):
    """
    Fetches details of a specific fuel entry by ID, including all attached photos.
    Enforces authorization:
    - Owners can view any fuel entry.
    - Operators can view only their own fuel entries.
    """
    entry = db.query(FuelEntry).filter(FuelEntry.id == id).first()
    if not entry:
        raise HTTPException(status_code=404, detail="Fuel entry not found")

    if current_user.role != UserRole.OWNER.value and entry.operator_id != current_user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied. Operators can only view their own fuel entries.",
        )

    return _format_entry_response(entry, entry.vehicle, entry.petrol_pump, entry.operator)


@router.patch("/{id}/verify", response_model=FuelEntryResponse, summary="Approve or Reject Entry")
def verify_fuel_entry(
    id: str,
    verify_in: FuelEntryVerify,
    db: Session = Depends(get_db),
    owner: User = Depends(get_current_owner),
):
    """
    Allows the Owner to Approve or Reject a fuel entry.
    Stores the review decision on the fuel entry.
    """
    if db.bind is not None and db.bind.dialect.name == "sqlite":
        db.query(FuelEntry).filter(FuelEntry.id == id).update(
            {FuelEntry.status: FuelEntry.status},
            synchronize_session=False,
        )

    entry = db.query(FuelEntry).filter(FuelEntry.id == id).first()
    if not entry:
        raise HTTPException(status_code=404, detail="Fuel entry not found")
    # Prevent repeated verification.
    db.query(Vehicle).filter(Vehicle.id == entry.vehicle_id).with_for_update().one()

    db.refresh(entry)
    if entry.status != FuelEntryStatus.PENDING.value:
        raise HTTPException(
            status_code=409,
            detail="Fuel entry has already been reviewed",
        )

    # Rejection reason is mandatory.
    if verify_in.status == FuelEntryStatus.REJECTED:
        if not verify_in.rejection_reason or not verify_in.rejection_reason.strip():
            raise HTTPException(
                status_code=400,
                detail="Rejection reason is required",
            )

    reviewed_at = datetime.now(timezone.utc)
    rejection_reason = (
        verify_in.rejection_reason if verify_in.status == FuelEntryStatus.REJECTED else None
    )

    updated_rows = (
        db.query(FuelEntry)
        .filter(
            FuelEntry.id == entry.id,
            FuelEntry.status == FuelEntryStatus.PENDING.value,
        )
        .update(
            {
                FuelEntry.status: verify_in.status.value,
                FuelEntry.rejection_reason: rejection_reason,
                FuelEntry.reviewed_by: owner.id,
                FuelEntry.reviewed_at: reviewed_at,
                FuelEntry.mileage_kmpl: None
                if verify_in.status == FuelEntryStatus.REJECTED
                else entry.mileage_kmpl,
            },
            synchronize_session=False,
        )
    )
    if updated_rows != 1:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="Fuel entry has already been reviewed",
        )

    db.expire(entry)
    entry = db.query(FuelEntry).filter(FuelEntry.id == id).one()

    if entry.status == FuelEntryStatus.REJECTED.value:
        db.flush()
        recalculate_vehicle_mileage(db, entry.vehicle_id)
    else:
        vehicle = db.query(Vehicle).filter(Vehicle.id == entry.vehicle_id).one()
        vehicle.current_odometer = get_previous_valid_odometer(db, vehicle)

    db.commit()
    db.refresh(entry)

    return _format_entry_response(entry, entry.vehicle, entry.petrol_pump, entry.operator)


def recalculate_vehicle_mileage(db: Session, vehicle_id: str):
    vehicle = db.query(Vehicle).filter(Vehicle.id == vehicle_id).first()

    all_entries = (
        db.query(FuelEntry)
        .filter(FuelEntry.vehicle_id == vehicle_id)
        .order_by(FuelEntry.created_at.asc(), FuelEntry.id.asc())
        .all()
    )
    if all_entries:
        first_entry = all_entries[0]
        baseline_odometer = (
            first_entry.current_odometer - first_entry.kms_driven
            if first_entry.kms_driven is not None
            else vehicle.current_odometer
        )
    else:
        baseline_odometer = vehicle.current_odometer

    entries = (
        db.query(FuelEntry)
        .filter(
            FuelEntry.vehicle_id == vehicle_id,
            or_(
                FuelEntry.status.is_(None),
                FuelEntry.status != FuelEntryStatus.REJECTED.value,
            ),
        )
        .order_by(FuelEntry.created_at.asc(), FuelEntry.id.asc())
        .all()
    )

    previous_odometer = baseline_odometer

    for entry in entries:
        entry.kms_driven = round(entry.current_odometer - previous_odometer, 2)
        entry.mileage_kmpl = calculate_mileage(
            previous_odometer=previous_odometer,
            current_odometer=entry.current_odometer,
            current_fuel_litres=entry.fuel_litres,
        )
        previous_odometer = entry.current_odometer

    vehicle.current_odometer = previous_odometer


def _format_entry_response(
    entry: FuelEntry, vehicle: Vehicle, pump: PetrolPump, operator: User
) -> dict:
    """Serialize a fuel entry and its directly stored evidence keys."""
    photos_data = []
    fuel_tank_url = None
    vehicle_evidence_url = None
    odometer_url = None
    pump_display_url = None
    receipt_url = None

    photo_fields = (
        ("FUEL_TANK", entry.fuel_tank_photo_key),
        ("ODOMETER", entry.odometer_photo_key),
        ("PUMP_DISPLAY", entry.pump_display_photo_key),
        ("RECEIPT", entry.receipt_photo_key),
    )
    for photo_type, photo_key in photo_fields:
        if photo_key:
            photo_id = PurePosixPath(photo_key).name
            viewable_url = _build_photo_retrieval_url(photo_id)
            legacy_vehicle_evidence = photo_type == "FUEL_TANK" and "--FUEL_TANK--" not in photo_id
            response_type = "VerificationStatus" if legacy_vehicle_evidence else photo_type
            photos_data.append(
                {
                    "id": photo_id,
                    "uploaded_photo_id": None,
                    "photo_type": response_type,
                    "photo_url": viewable_url,
                    "created_at": entry.created_at,
                }
            )
            if photo_type == "FUEL_TANK" and legacy_vehicle_evidence:
                vehicle_evidence_url = viewable_url
            elif photo_type == "FUEL_TANK":
                fuel_tank_url = viewable_url
            elif photo_type == "ODOMETER":
                odometer_url = viewable_url
            elif photo_type == "PUMP_DISPLAY":
                pump_display_url = viewable_url
            elif photo_type == "RECEIPT":
                receipt_url = viewable_url

    return {
        "id": entry.id,
        "vehicle_id": entry.vehicle_id,
        "petrol_pump_id": entry.petrol_pump_id,
        "operator_id": entry.operator_id,
        "reviewed_by": entry.reviewed_by,
        "driver_name": entry.driver_name,
        "fuel_tank_photo_key": entry.fuel_tank_photo_key,
        "odometer_photo_key": entry.odometer_photo_key,
        "pump_display_photo_key": entry.pump_display_photo_key,
        "receipt_photo_key": entry.receipt_photo_key,
        "current_odometer": entry.current_odometer,
        "previous_odometer": (
            entry.current_odometer - entry.kms_driven if entry.kms_driven is not None else None
        ),
        "fuel_litres": entry.fuel_litres,
        "fuel_amount": entry.fuel_amount,
        "kms_driven": entry.kms_driven,
        "mileage_kmpl": entry.mileage_kmpl,
        "photos": photos_data,
        "photo_fuel_tank_url": fuel_tank_url,
        "photo_vehicle_evidence_url": vehicle_evidence_url,
        "photo_odometer_url": odometer_url,
        "photo_pump_display_url": pump_display_url,
        "photo_receipt_url": receipt_url,
        "latitude": entry.latitude,
        "longitude": entry.longitude,
        "accuracy_m": entry.accuracy_m,
        "distance_from_pump_m": entry.distance_from_pump_m,
        "is_location_verified": True,
        "status": entry.status,
        "rejection_reason": entry.rejection_reason,
        "reviewed_at": entry.reviewed_at,
        "created_at": entry.created_at,
        "vehicle_number": vehicle.vehicle_number if vehicle else None,
        "petrol_pump_name": pump.name if pump else None,
        "operator_name": operator.full_name or operator.username if operator else None,
    }


@router.post("/verify-location")
def verify_location(
    data: GeofenceVerifyRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_operator),
):
    pump = (
        db.query(PetrolPump)
        .filter(
            PetrolPump.id == data.petrol_pump_id,
            PetrolPump.is_active.is_(True),
        )
        .first()
    )

    if not pump:
        raise HTTPException(
            status_code=404,
            detail="Authorized petrol pump not found",
        )

    is_verified = verify_geofence(
        data.latitude,
        data.longitude,
        pump.latitude,
        pump.longitude,
        data.accuracy_m,
        pump.radius_meters,
    )

    if not is_verified:
        raise HTTPException(
            status_code=403,
            detail="Outside authorized area or insufficient GPS accuracy",
        )

    distance = calculate_distance_m(
        data.latitude,
        data.longitude,
        pump.latitude,
        pump.longitude,
    )

    return {
        "is_location_verified": True,
        "petrol_pump_id": pump.id,
        "petrol_pump_name": pump.name,
        "distance_from_pump_m": round(distance, 2),
        "gps_verification_token": create_gps_verification_token(
            user_id=current_user.id, pump_id=pump.id
        ),
        "expires_in": 900,
        "message": "Location verified. Camera capture allowed.",
    }
