"""Collections are looked up on TMDB again

A collection was given the first TMDB collection listed under its name. TMDB can hold two under one name
("Home Alone Collection" is two of them, and so is "木乃伊（系列）" in zh-CN), so a saved answer can be the wrong
one of the two. The saved answers are dropped, and the next run asks again and tells such a pair apart.

Revision ID: 0030_collection_lookups_start_again
Revises: 0029_one_name_per_title_kind
Create Date: 2026-12-13 00:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "0030_collection_lookups_start_again"
down_revision: Union[str, None] = "0029_one_name_per_title_kind"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.get_bind().execute(sa.text("DELETE FROM settings WHERE key = 'poster_collection_tmdb_cache'"))


def downgrade() -> None:
    # Data migrations are not reversible
    pass
