import sqlalchemy as sa
from alembic import op


revision = "ea41bf83f296"
down_revision = "df93c6b0a251"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "playground_inspection_label",
        sa.Column("inspection_kind", sa.String(30), primary_key=True),
        sa.Column("label", sa.String(100), nullable=False),
    )
    op.create_table(
        "playground_inspection_block",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("inspection_kind", sa.String(30), nullable=False),
        sa.Column("template_id", sa.Integer(), sa.ForeignKey("safety_inspection_template.id"), nullable=False),
        sa.Column("placement", sa.String(10), nullable=False),
        sa.Column("position_index", sa.Integer(), nullable=False),
        sa.Column("all_types", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("revision", sa.Integer(), server_default="1", nullable=False),
        sa.UniqueConstraint("inspection_kind", "template_id", name="uq_playground_block_template"),
        sa.CheckConstraint("placement IN ('before', 'after')", name="ck_playground_block_placement"),
        sa.CheckConstraint("position_index > 0", name="ck_playground_block_position"),
    )
    op.create_index("ix_playground_inspection_block_template_id", "playground_inspection_block", ["template_id"])
    op.create_table(
        "playground_block_type",
        sa.Column("block_id", sa.Integer(), sa.ForeignKey("playground_inspection_block.id"), primary_key=True),
        sa.Column("equipment_type_id", sa.Integer(), sa.ForeignKey("playground_equipment_type.id"), primary_key=True),
    )


def downgrade():
    op.drop_table("playground_block_type")
    op.drop_table("playground_inspection_block")
    op.drop_table("playground_inspection_label")
