import sqlalchemy as sa
from alembic import op

revision = "ce48f6a0b213"
down_revision = "bd37e5f9a102"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("safety_inspection_job") as batch_op:
        batch_op.add_column(sa.Column("replacement_job_id", sa.Integer(), nullable=True))
        batch_op.create_foreign_key("fk_safety_job_replacement", "safety_inspection_job", ["replacement_job_id"], ["id"])
        batch_op.create_index("ix_safety_inspection_job_replacement_job_id", ["replacement_job_id"])


def downgrade():
    with op.batch_alter_table("safety_inspection_job") as batch_op:
        batch_op.drop_index("ix_safety_inspection_job_replacement_job_id")
        batch_op.drop_constraint("fk_safety_job_replacement", type_="foreignkey")
        batch_op.drop_column("replacement_job_id")
