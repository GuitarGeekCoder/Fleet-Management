"""Move photo metadata into fuel entries and align tables with the four-table ERD.

Revision ID: 0009_four_table_erd
Revises: 0008_gemini_fuel_amount
"""

from typing import Sequence, Union

from alembic import context, op
import sqlalchemy as sa


revision: str = "0009_four_table_erd"
down_revision: Union[str, None] = "0008_gemini_fuel_amount"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _ensure_entry_photos_are_in_s3() -> None:
    if context.is_offline_mode():
        return

    bind = op.get_bind()
    unmigrated_count = bind.execute(
        sa.text(
            """
            SELECT COUNT(*)
            FROM entry_photos AS ep
            LEFT JOIN uploaded_photos AS up
              ON up.id = ep.uploaded_photo_id
              OR ep.photo_url LIKE '%' || up.id
            WHERE up.id IS NULL OR up.storage_type != 's3'
            """
        )
    ).scalar_one()
    if unmigrated_count:
        raise RuntimeError(
            "Cannot migrate fuel photos: some linked photos are not in S3. "
            "Migrate the linked photos and records to S3 before retrying Alembic."
        )


def upgrade() -> None:
    _ensure_entry_photos_are_in_s3()

    with op.batch_alter_table("vehicles") as batch_op:
        batch_op.alter_column(
            "initial_odometer",
            new_column_name="current_odometer",
            existing_type=sa.Float(),
            existing_nullable=False,
        )

    with op.batch_alter_table("fuel_entries") as batch_op:
        batch_op.add_column(sa.Column("driver_name", sa.String(), nullable=True))
        batch_op.add_column(sa.Column("fuel_tank_photo_key", sa.String(), nullable=True))
        batch_op.add_column(sa.Column("odometer_photo_key", sa.String(), nullable=True))
        batch_op.add_column(sa.Column("pump_display_photo_key", sa.String(), nullable=True))
        batch_op.add_column(sa.Column("receipt_photo_key", sa.String(), nullable=True))
        batch_op.alter_column(
            "distance_km",
            new_column_name="kms_driven",
            existing_type=sa.Float(),
            existing_nullable=True,
        )

    op.execute(
        sa.text(
            """
            UPDATE vehicles
            SET current_odometer = COALESCE(
                (
                    SELECT fe.current_odometer
                    FROM fuel_entries AS fe
                    WHERE fe.vehicle_id = vehicles.id
                      AND COALESCE(fe.status, '') != 'REJECTED'
                    ORDER BY fe.created_at DESC, fe.id DESC
                    LIMIT 1
                ),
                current_odometer
            )
            """
        )
    )
    op.execute(
        sa.text(
            """
            UPDATE fuel_entries
            SET fuel_tank_photo_key = (
                    SELECT up.storage_reference
                    FROM entry_photos AS ep
                    JOIN uploaded_photos AS up
                      ON up.id = ep.uploaded_photo_id
                      OR ep.photo_url LIKE '%' || up.id
                    WHERE ep.fuel_entry_id = fuel_entries.id
                      AND ep.photo_type IN ('FUEL_TANK', 'PLATE')
                    ORDER BY ep.created_at
                    LIMIT 1
                ),
                odometer_photo_key = (
                    SELECT up.storage_reference
                    FROM entry_photos AS ep
                    JOIN uploaded_photos AS up
                      ON up.id = ep.uploaded_photo_id
                      OR ep.photo_url LIKE '%' || up.id
                    WHERE ep.fuel_entry_id = fuel_entries.id
                      AND ep.photo_type = 'ODOMETER'
                    ORDER BY ep.created_at
                    LIMIT 1
                ),
                pump_display_photo_key = (
                    SELECT up.storage_reference
                    FROM entry_photos AS ep
                    JOIN uploaded_photos AS up
                      ON up.id = ep.uploaded_photo_id
                      OR ep.photo_url LIKE '%' || up.id
                    WHERE ep.fuel_entry_id = fuel_entries.id
                      AND ep.photo_type = 'PUMP_DISPLAY'
                    ORDER BY ep.created_at
                    LIMIT 1
                ),
                receipt_photo_key = (
                    SELECT up.storage_reference
                    FROM entry_photos AS ep
                    JOIN uploaded_photos AS up
                      ON up.id = ep.uploaded_photo_id
                      OR ep.photo_url LIKE '%' || up.id
                    WHERE ep.fuel_entry_id = fuel_entries.id
                      AND ep.photo_type = 'RECEIPT'
                    ORDER BY ep.created_at
                    LIMIT 1
                )
            """
        )
    )
    op.execute(
        sa.text(
            """
            UPDATE fuel_entries
            SET driver_name = (
                SELECT COALESCE(NULLIF(users.full_name, ''), users.username)
                FROM users
                WHERE users.id = fuel_entries.operator_id
            ),
                kms_driven = COALESCE(kms_driven, current_odometer - previous_odometer)
            """
        )
    )
    op.execute(sa.text("UPDATE fuel_entries SET mileage_kmpl = NULL WHERE status = 'REJECTED'"))

    with op.batch_alter_table("fuel_entries") as batch_op:
        batch_op.alter_column(
            "driver_name",
            existing_type=sa.String(),
            nullable=False,
        )
        batch_op.drop_column("previous_odometer")
        batch_op.drop_column("legacy_is_full_tank")
        batch_op.drop_column("is_location_verified")
        batch_op.drop_column("ocr_odometer_status")
        batch_op.drop_column("ocr_odometer_value")
        batch_op.drop_column("ocr_fuel_status")
        batch_op.drop_column("ocr_fuel_value")
        batch_op.drop_column("needs_manual_review")
        batch_op.drop_column("ocr_notes")
        batch_op.create_unique_constraint(
            "uq_fuel_entries_fuel_tank_photo_key", ["fuel_tank_photo_key"]
        )
        batch_op.create_unique_constraint(
            "uq_fuel_entries_odometer_photo_key", ["odometer_photo_key"]
        )
        batch_op.create_unique_constraint(
            "uq_fuel_entries_pump_display_photo_key", ["pump_display_photo_key"]
        )
        batch_op.create_unique_constraint(
            "uq_fuel_entries_receipt_photo_key", ["receipt_photo_key"]
        )

    with op.batch_alter_table("petrol_pumps") as batch_op:
        batch_op.drop_constraint("uq_petrol_pumps_lat_lon", type_="unique")

    op.drop_index("ix_audit_logs_fuel_entry_id", table_name="audit_logs")
    op.drop_table("audit_logs")
    op.drop_index("ix_entry_photos_fuel_entry_id", table_name="entry_photos")
    op.drop_table("entry_photos")
    op.drop_index("ix_uploaded_photos_fuel_entry_id", table_name="uploaded_photos")
    op.drop_index("ix_uploaded_photos_is_used", table_name="uploaded_photos")
    op.drop_index("ix_uploaded_photos_uploader_id", table_name="uploaded_photos")
    op.drop_index("ix_uploaded_photos_petrol_pump_id", table_name="uploaded_photos")
    op.drop_table("uploaded_photos")

    op.create_index(
        "ix_fuel_entries_operator_id",
        "fuel_entries",
        ["operator_id"],
        unique=False,
    )
    op.create_index(
        "ix_fuel_entries_created_at",
        "fuel_entries",
        ["created_at"],
        unique=False,
    )


def downgrade() -> None:
    raise NotImplementedError(
        "The four-table migration drops audit history and photo metadata; restore a database "
        "backup to reverse it."
    )
