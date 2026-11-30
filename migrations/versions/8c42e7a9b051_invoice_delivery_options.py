from alembic import op
import sqlalchemy as sa


revision = "8c42e7a9b051"
down_revision = "7b21d6f8a039"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("wowi_company_code") as batch:
        batch.add_column(sa.Column("invoice_delivery_recipients", sa.JSON()))
    with op.batch_alter_table("invoice") as batch:
        batch.add_column(sa.Column("delivery_without_attachments", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade():
    with op.batch_alter_table("invoice") as batch:
        batch.drop_column("delivery_without_attachments")
    with op.batch_alter_table("wowi_company_code") as batch:
        batch.drop_column("invoice_delivery_recipients")
