from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.mysql import MEDIUMBLOB


revision = "3b7e9f1a5c62"
down_revision = "2a6d8e0f4b91"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("safety_inspection_category") as batch:
        batch.add_column(sa.Column("icon_data", sa.LargeBinary().with_variant(MEDIUMBLOB(), "mysql", "mariadb")))
        batch.add_column(sa.Column("icon_version", sa.String(64)))


def downgrade():
    with op.batch_alter_table("safety_inspection_category") as batch:
        batch.drop_column("icon_version")
        batch.drop_column("icon_data")
