from alembic import op
import sqlalchemy as sa


revision = "ce971b458ad2"
down_revision = "91dc2b8aef37"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "playground_equipment",
        sa.Column("inspection_exempt", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade():
    op.drop_column("playground_equipment", "inspection_exempt")
