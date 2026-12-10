from alembic import op
import sqlalchemy as sa


revision = "6e2c8a9b4d10"
down_revision = "5d9a3b7c1e82"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("commission", sa.Column("preferred_contact_refs", sa.JSON(), nullable=True))


def downgrade():
    op.drop_column("commission", "preferred_contact_refs")
