import sqlalchemy as sa
from alembic import op


revision = "4f2c8a93de71"
down_revision = "ea41bf83f296"
branch_labels = None
depends_on = None

TABLES = (
    "safety_inspection_template",
    "safety_inspection_template_item",
    "safety_inspection_result",
)


def upgrade():
    for table in TABLES:
        op.add_column(
            table,
            sa.Column("require_not_present_note", sa.Boolean(), nullable=False, server_default=sa.true()),
        )


def downgrade():
    for table in reversed(TABLES):
        op.drop_column(table, "require_not_present_note")
