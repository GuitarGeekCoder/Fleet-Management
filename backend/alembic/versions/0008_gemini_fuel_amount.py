"""Store the Gemini-extracted fuel purchase total."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0008_gemini_fuel_amount"
down_revision: Union[str, None] = "0007_odometer_based_mileage"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("fuel_entries", sa.Column("fuel_amount", sa.Float(), nullable=True))


def downgrade() -> None:
    op.drop_column("fuel_entries", "fuel_amount")
