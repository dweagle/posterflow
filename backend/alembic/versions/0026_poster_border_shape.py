"""add the rounded border's shape to poster_borders

An overlay's edge band stays inside a rounded border and follows its corners.

Revision ID: 0026_poster_border_shape
Revises: 0025_poster_borders
Create Date: 2026-12-05 00:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "0026_poster_border_shape"
down_revision: Union[str, None] = "0025_poster_borders"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("poster_borders", sa.Column("band_width", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("poster_borders", sa.Column("inner_radius", sa.Integer(), nullable=False, server_default="0"))


def downgrade() -> None:
    with op.batch_alter_table("poster_borders") as batch:
        batch.drop_column("inner_radius")
        batch.drop_column("band_width")
