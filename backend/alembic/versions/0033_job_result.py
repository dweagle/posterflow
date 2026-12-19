"""add what a finished job hands back to its page to jobs

A finished Match Report was held in the app's memory for the page to read back. It is kept on
the report's own job row instead, for an hour after the job ends.

Revision ID: 0033_job_result
Revises: 0032_job_start_on_its_row
Create Date: 2026-12-19 00:00:01

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "0033_job_result"
down_revision: Union[str, None] = "0032_job_start_on_its_row"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("result", sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("jobs") as batch:
        batch.drop_column("result")
