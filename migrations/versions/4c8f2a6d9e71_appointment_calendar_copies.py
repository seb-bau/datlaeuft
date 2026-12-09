from alembic import op
import sqlalchemy as sa


revision = "4c8f2a6d9e71"
down_revision = "3b7e9f1a5c62"
branch_labels = None
depends_on = None


def upgrade():
    if op.get_context().as_sql or "appointment_calendar_copy_user_ids" not in {
        column["name"] for column in sa.inspect(op.get_bind()).get_columns("user_account")
    }:
        with op.batch_alter_table("user_account") as batch:
            batch.add_column(sa.Column("appointment_calendar_copy_user_ids", sa.JSON(), nullable=True))


def downgrade():
    with op.batch_alter_table("user_account") as batch:
        batch.drop_column("appointment_calendar_copy_user_ids")
