"""Fuel entry model for odometer readings, fuel data, evidence, GPS, and review state."""

import uuid
from datetime import datetime, timezone

from sqlalchemy import Column, DateTime, Float, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import relationship

from app.core.database import Base
from app.core.enums import FuelEntryStatus


class FuelEntry(Base):
    __tablename__ = "fuel_entries"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    vehicle_id = Column(String, ForeignKey("vehicles.id"), nullable=False, index=True)
    petrol_pump_id = Column(String, ForeignKey("petrol_pumps.id"), nullable=False, index=True)
    operator_id = Column(String, ForeignKey("users.id"), nullable=False, index=True)
    reviewed_by = Column(String, ForeignKey("users.id"), nullable=True)
    driver_name = Column(String, nullable=False)
    fuel_tank_photo_key = Column(String, nullable=True)
    odometer_photo_key = Column(String, nullable=True)
    pump_display_photo_key = Column(String, nullable=True)
    receipt_photo_key = Column(String, nullable=True)
    current_odometer = Column(Float, nullable=False)
    fuel_litres = Column(Float, nullable=False)
    fuel_amount = Column(Float, nullable=True)
    kms_driven = Column(Float, nullable=True)
    mileage_kmpl = Column(Float, nullable=True)
    latitude = Column(Float, nullable=True)
    longitude = Column(Float, nullable=True)
    accuracy_m = Column(Float, nullable=True)
    distance_from_pump_m = Column(Float, nullable=True)
    status = Column(String, default=FuelEntryStatus.PENDING.value, index=True)
    rejection_reason = Column(String, nullable=True)
    reviewed_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), index=True)

    __table_args__ = (
        UniqueConstraint("vehicle_id", name="uq_fuel_entries_vehicle_id"),
        UniqueConstraint("fuel_tank_photo_key", name="uq_fuel_entries_fuel_tank_photo_key"),
        UniqueConstraint("odometer_photo_key", name="uq_fuel_entries_odometer_photo_key"),
        UniqueConstraint("pump_display_photo_key", name="uq_fuel_entries_pump_display_photo_key"),
        UniqueConstraint("receipt_photo_key", name="uq_fuel_entries_receipt_photo_key"),
    )

    vehicle = relationship("Vehicle")
    petrol_pump = relationship("PetrolPump")
    operator = relationship("User", foreign_keys=[operator_id])
