"""Enforce a single fuel entry row per vehicle.

Revision ID: 0010_single_fuel_entry_per_vehicle
Revises: 0009_four_table_erd
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0010_single_fuel_entry"
down_revision: Union[str, None] = "0009_four_table_erd"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Keep only the latest fuel entry row per vehicle before enforcing uniqueness.
    op.execute(
        sa.text(
            """
            DELETE FROM fuel_entries
            WHERE id NOT IN (
                SELECT id
                FROM (
                    SELECT id,
                           ROW_NUMBER() OVER (
                               PARTITION BY vehicle_id
                               ORDER BY created_at DESC, id DESC
                           ) AS rn
                    FROM fuel_entries
                ) AS ranked
                WHERE rn = 1
            )
            """
        )
    )

    with op.batch_alter_table("fuel_entries") as batch_op:
        batch_op.create_unique_constraint("uq_fuel_entries_vehicle_id", ["vehicle_id"])


def downgrade() -> None:
    down_revision = '0009_four_table_erd'
    with op.batch_alter_table("fuel_entries") as batch_op:
        batch_op.drop_constraint("uq_fuel_entries_vehicle_id", type_="unique")
