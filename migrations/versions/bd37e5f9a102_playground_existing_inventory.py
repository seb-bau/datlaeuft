import sqlalchemy as sa
from alembic import op

revision = "bd37e5f9a102"
down_revision = "ab26c4d8e0f1"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("playground_equipment") as batch_op:
        batch_op.add_column(sa.Column("inventory_recorded_on", sa.Date(), nullable=True))
    with op.batch_alter_table("safety_inspection_group") as batch_op:
        batch_op.add_column(sa.Column("due_at_period_start", sa.Boolean(), server_default=sa.false(), nullable=False))


def downgrade():
    with op.batch_alter_table("safety_inspection_group") as batch_op:
        batch_op.drop_column("due_at_period_start")
    with op.batch_alter_table("playground_equipment") as batch_op:
        batch_op.drop_column("inventory_recorded_on")
