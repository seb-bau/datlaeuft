from alembic import op
import sqlalchemy as sa


revision = "ce3127f48b06"
down_revision = "ab41d63e092c"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "safety_inspection_result",
        sa.Column("not_present_acknowledged_version", sa.Integer(), nullable=True),
    )


def downgrade():
    op.drop_column("safety_inspection_result", "not_present_acknowledged_version")
