"""Use every valid fuel entry as an odometer mileage interval.

Revision ID: 0007_odometer_based_mileage
Revises: 0006_s3_photo_default
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0007_odometer_based_mileage"
down_revision: Union[str, None] = "0006_s3_photo_default"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        sa.text(
            """
            WITH valid_entries AS (
                SELECT
                    entries.id,
                    entries.current_odometer,
                    entries.fuel_litres,
                    vehicles.initial_odometer,
                    LAG(entries.current_odometer) OVER (
                        PARTITION BY entries.vehicle_id
                        ORDER BY entries.current_odometer, entries.created_at, entries.id
                    ) AS previous_valid_odometer
                FROM fuel_entries AS entries
                JOIN vehicles ON vehicles.id = entries.vehicle_id
                WHERE COALESCE(entries.status, '') != 'REJECTED'
            )
            UPDATE fuel_entries
            SET previous_odometer = COALESCE(
                    valid_entries.previous_valid_odometer,
                    valid_entries.initial_odometer
                ),
                distance_km = ROUND(CAST(
                    valid_entries.current_odometer - COALESCE(
                        valid_entries.previous_valid_odometer,
                        valid_entries.initial_odometer
                    ) AS NUMERIC
                ), 2),
                mileage_kmpl = CASE
                    WHEN valid_entries.current_odometer > COALESCE(
                        valid_entries.previous_valid_odometer,
                        valid_entries.initial_odometer
                    ) AND valid_entries.fuel_litres > 0
                    THEN ROUND(CAST(
                        (valid_entries.current_odometer - COALESCE(
                            valid_entries.previous_valid_odometer,
                            valid_entries.initial_odometer
                        )) / valid_entries.fuel_litres AS NUMERIC
                    ), 2)
                    ELSE NULL
                END
            FROM valid_entries
            WHERE fuel_entries.id = valid_entries.id
            """
        )
    )
    op.execute(
        sa.text(
            "UPDATE fuel_entries SET mileage_kmpl = NULL WHERE status = 'REJECTED'"
        )
    )

    with op.batch_alter_table("fuel_entries") as batch_op:
        batch_op.alter_column(
            "is_full_tank",
            new_column_name="legacy_is_full_tank",
            existing_type=sa.Boolean(),
            existing_nullable=False,
            nullable=True,
        )


def downgrade() -> None:
    op.execute(
        sa.text(
            "UPDATE fuel_entries SET legacy_is_full_tank = 1 "
            "WHERE legacy_is_full_tank IS NULL"
        )
    )
    with op.batch_alter_table("fuel_entries") as batch_op:
        batch_op.alter_column(
            "legacy_is_full_tank",
            new_column_name="is_full_tank",
            existing_type=sa.Boolean(),
            existing_nullable=True,
            nullable=False,
        )
