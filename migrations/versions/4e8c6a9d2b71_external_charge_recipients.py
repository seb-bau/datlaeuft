import sqlalchemy as sa
from alembic import op

revision = "4e8c6a9d2b71"
down_revision = "9d53f8b2c160"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("wowi_company_code") as batch:
        batch.add_column(sa.Column("external_charge_delivery_recipients", sa.JSON()))


def downgrade():
    with op.batch_alter_table("wowi_company_code") as batch:
        batch.drop_column("external_charge_delivery_recipients")
