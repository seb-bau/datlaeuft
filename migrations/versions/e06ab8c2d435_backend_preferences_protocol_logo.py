import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.mysql import MEDIUMBLOB

revision = "e06ab8c2d435"
down_revision = "df59a7b1c324"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("user_account") as batch:
        batch.add_column(sa.Column("web_list_preferences", sa.JSON(), nullable=True))
    with op.batch_alter_table("wowi_company_code") as batch:
        batch.add_column(sa.Column("inspection_logo_data", sa.LargeBinary().with_variant(MEDIUMBLOB(), "mysql", "mariadb"), nullable=True))
        batch.add_column(sa.Column("inspection_logo_version", sa.String(64), nullable=True))


def downgrade():
    with op.batch_alter_table("wowi_company_code") as batch:
        batch.drop_column("inspection_logo_version")
        batch.drop_column("inspection_logo_data")
    with op.batch_alter_table("user_account") as batch:
        batch.drop_column("web_list_preferences")
