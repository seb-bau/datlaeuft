from alembic import op
import sqlalchemy as sa


revision = "1f7c9a2d4b68"
down_revision = "e06ab8c2d435"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "mobile_sync_conflict",
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("user_account.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("operation_id", sa.String(36), primary_key=True),
        sa.Column("commission_id", sa.Integer(), sa.ForeignKey("commission.id", ondelete="SET NULL")),
        sa.Column("method", sa.String(6), nullable=False),
        sa.Column("path", sa.String(512), nullable=False),
        sa.Column("base_path", sa.String(512), nullable=False),
        sa.Column("details", sa.JSON(), nullable=False),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_mobile_sync_conflict_last_seen", "mobile_sync_conflict", ["last_seen_at"])


def downgrade():
    op.drop_table("mobile_sync_conflict")
