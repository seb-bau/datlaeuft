from alembic import op
import sqlalchemy as sa


revision = "5d9a3b7c1e82"
down_revision = "4c8f2a6d9e71"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("user_account") as batch:
        batch.add_column(sa.Column("dashboard_preferences", sa.JSON(), nullable=True))


def downgrade():
    with op.batch_alter_table("user_account") as batch:
        batch.drop_column("dashboard_preferences")
