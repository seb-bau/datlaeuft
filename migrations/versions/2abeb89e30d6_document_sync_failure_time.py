from alembic import op
import sqlalchemy as sa


revision = "2abeb89e30d6"
down_revision = "ef64b2a1c793"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("commission", sa.Column("document_sync_failed_at", sa.DateTime(timezone=True), nullable=True))


def downgrade():
    op.drop_column("commission", "document_sync_failed_at")
