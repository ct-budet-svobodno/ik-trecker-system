"""Store the faculty selected in the registration form."""

import sqlalchemy as sa
from alembic import op

revision = "0043"
down_revision = "0042"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("user_profiles", sa.Column("faculty", sa.String(16), nullable=True))


def downgrade():
    with op.batch_alter_table("user_profiles") as batch:
        batch.drop_column("faculty")
