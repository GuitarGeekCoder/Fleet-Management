"""Add indexes for common fuel-entry filters.

Revision ID: 0010_fuel_entry_filter_indexes
Revises: 0009_four_table_erd
"""

from typing import Sequence, Union

from alembic import op


revision: str = "0010_fuel_entry_filter_indexes"
down_revision: Union[str, None] = "0009_four_table_erd"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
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
    op.drop_index("ix_fuel_entries_created_at", table_name="fuel_entries")
    op.drop_index("ix_fuel_entries_operator_id", table_name="fuel_entries")
