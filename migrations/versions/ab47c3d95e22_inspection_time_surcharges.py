from alembic import op
import sqlalchemy as sa


revision = "ab47c3d95e22"
down_revision = "91f3d7c5a2b8"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "safety_inspection_time_surcharge",
        sa.Column("template_id", sa.Integer(), sa.ForeignKey("safety_inspection_template.id", ondelete="CASCADE"), nullable=False),
        sa.Column("object_type", sa.String(30), nullable=False),
        sa.Column("object_erp_id", sa.Integer(), nullable=False),
        sa.Column("minutes", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("template_id", "object_type", "object_erp_id"),
        sa.CheckConstraint("minutes > 0", name="ck_inspection_surcharge_minutes"),
        sa.CheckConstraint("object_erp_id > 0", name="ck_inspection_surcharge_object_id"),
        sa.CheckConstraint(
            "object_type IN ('economic_unit', 'building', 'use_unit')", name="ck_inspection_surcharge_object_type",
        ),
    )
    op.add_column("safety_inspection_job", sa.Column("time_surcharge_minutes", sa.Integer(), nullable=True))


def downgrade():
    op.drop_column("safety_inspection_job", "time_surcharge_minutes")
    op.drop_table("safety_inspection_time_surcharge")
