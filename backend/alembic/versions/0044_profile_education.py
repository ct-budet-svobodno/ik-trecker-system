"""Keep bachelor's and master's records independently."""

import sqlalchemy as sa
from alembic import op

revision = "0044"
down_revision = "0043"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("user_profiles", sa.Column("education", sa.JSON(), nullable=True))


def downgrade():
    with op.batch_alter_table("user_profiles") as batch:
        batch.drop_column("education")
