from alembic import op
import sqlalchemy as sa


revision = "91f3d7c5a2b8"
down_revision = "6e2c8a9b4d10"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("wowi_use_unit", sa.Column("usage_type_erp_id", sa.Integer(), nullable=True))
    op.add_column("wowi_use_unit", sa.Column("usage_type_name", sa.String(255), nullable=True))
    op.add_column("wowi_use_unit", sa.Column("usage_type_valid_from", sa.Date(), nullable=True))
    op.add_column("wowi_use_unit", sa.Column("usage_type_valid_to", sa.Date(), nullable=True))
    op.create_index("ix_wowi_use_unit_usage_type_erp_id", "wowi_use_unit", ["usage_type_erp_id"])


def downgrade():
    op.drop_index("ix_wowi_use_unit_usage_type_erp_id", table_name="wowi_use_unit")
    for name in ("usage_type_valid_to", "usage_type_valid_from", "usage_type_name", "usage_type_erp_id"):
        op.drop_column("wowi_use_unit", name)
