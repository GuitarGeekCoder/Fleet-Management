from math import isfinite
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.core.enums import FuelEntryStatus
from app.models import FuelEntry, Vehicle


def get_previous_valid_odometer(db: Session, vehicle: Vehicle) -> float:
    latest_entry = (
        db.query(FuelEntry)
        .filter(
            FuelEntry.vehicle_id == vehicle.id,
            or_(
                FuelEntry.status.is_(None),
                FuelEntry.status != FuelEntryStatus.REJECTED.value,
            ),
        )
        .order_by(FuelEntry.created_at.desc(), FuelEntry.id.desc())
        .first()
    )
    return latest_entry.current_odometer if latest_entry else vehicle.current_odometer


def calculate_mileage(
    previous_odometer: float,
    current_odometer: float,
    current_fuel_litres: float,
) -> float:

    values = [
        previous_odometer,
        current_odometer,
        current_fuel_litres,
    ]

    if not all(isfinite(value) for value in values):
        raise ValueError("Invalid numeric values")

    if previous_odometer < 0:
        raise ValueError("Invalid previous odometer")

    if current_odometer <= previous_odometer:
        raise ValueError("Invalid current odometer")

    if current_fuel_litres <= 0:
        raise ValueError("Fuel quantity must be positive")

    return round((current_odometer - previous_odometer) / current_fuel_litres, 2)
