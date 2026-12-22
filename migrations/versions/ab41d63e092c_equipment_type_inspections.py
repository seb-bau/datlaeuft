from alembic import op
import sqlalchemy as sa


revision = "ab41d63e092c"
down_revision = "df7c91e24a63"
branch_labels = None
depends_on = None

fields = ("requires_visual_inspection", "requires_operational_inspection", "requires_annual_inspection")


def upgrade():
    for name in fields:
        op.add_column(
            "playground_equipment_type",
            sa.Column(name, sa.Boolean(), nullable=False, server_default=sa.true()),
        )


def downgrade():
    for name in fields:
        op.drop_column("playground_equipment_type", name)
