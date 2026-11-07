"""Remember the timezone used to interpret task timing phrases."""

from typing import Optional, Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0026_task_timing_timezone"
down_revision: Optional[str] = "0025_parking_focus"
branch_labels: Optional[Union[str, Sequence[str]]] = None
depends_on: Optional[Union[str, Sequence[str]]] = None


def upgrade() -> None:
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("tasks")}
    if "timing_timezone" not in columns:
        op.add_column("tasks", sa.Column("timing_timezone", sa.Text(), nullable=True))


def downgrade() -> None:
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("tasks")}
    if "timing_timezone" in columns:
        op.drop_column("tasks", "timing_timezone")
