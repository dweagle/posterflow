"""The single flow setting from before workflows is removed

Before workflows could be saved by name, the one workflow's steps were kept in the setting
`poster_flow_config`. Its steps were copied into the first saved workflow when workflows arrived, and
nothing reads the setting any more.

Revision ID: 0034_single_flow_setting_removed
Revises: 0033_job_result
Create Date: 2026-12-22 00:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "0034_single_flow_setting_removed"
down_revision: Union[str, None] = "0033_job_result"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.get_bind().execute(sa.text("DELETE FROM settings WHERE key = 'poster_flow_config'"))


def downgrade() -> None:
    # Data migrations are not reversible
    pass
