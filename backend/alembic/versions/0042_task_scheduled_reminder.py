"""Add a scheduled reminder to tasks."""
from alembic import op
import sqlalchemy as sa

revision = "0042"
down_revision = "0041"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("tasks", sa.Column("scheduled_reminder_at", sa.DateTime(), nullable=True))
    op.create_index("ix_tasks_scheduled_reminder_at", "tasks", ["scheduled_reminder_at"])


def downgrade():
    op.drop_index("ix_tasks_scheduled_reminder_at", table_name="tasks")
    with op.batch_alter_table("tasks") as batch:
        batch.drop_column("scheduled_reminder_at")
