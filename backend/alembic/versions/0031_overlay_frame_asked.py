"""add the day a badge on a video frame last asked its server for a card to overlay_items

An episode badged on a frame from its video is asked for a card of the server's own. One that aired
long ago is asked once a week instead of at every run, so its record keeps the day of the last ask.

Revision ID: 0031_overlay_frame_asked
Revises: 0030_collection_lookups_start_again
Create Date: 2026-12-18 00:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "0031_overlay_frame_asked"
down_revision: Union[str, None] = "0030_collection_lookups_start_again"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("overlay_items", sa.Column("frame_asked", sa.String(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("overlay_items") as batch:
        batch.drop_column("frame_asked")
