"""add what a queued job runs, and with what, to jobs

A job waiting in the queue was a function call held in the app's memory, lost at a restart. The
row keeps the function's place and its arguments from now on, so the queue can start a job from
its row alone. Both are emptied once the job has ended.

Revision ID: 0032_job_start_on_its_row
Revises: 0031_overlay_frame_asked
Create Date: 2026-12-19 00:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "0032_job_start_on_its_row"
down_revision: Union[str, None] = "0031_overlay_frame_asked"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("runner", sa.String(), nullable=True))
    op.add_column("jobs", sa.Column("args", sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("jobs") as batch:
        batch.drop_column("args")
        batch.drop_column("runner")
