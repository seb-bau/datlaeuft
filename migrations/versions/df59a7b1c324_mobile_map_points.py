import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.mysql import MEDIUMBLOB

revision = "df59a7b1c324"
down_revision = "ce48f6a0b213"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "map_point",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("description", sa.Text()),
        sa.Column("latitude", sa.Float(), nullable=False),
        sa.Column("longitude", sa.Float(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("logo_data", sa.LargeBinary().with_variant(MEDIUMBLOB(), "mysql", "mariadb")),
        sa.Column("logo_version", sa.String(64)),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("latitude >= -90 AND latitude <= 90", name="ck_map_point_latitude"),
        sa.CheckConstraint("longitude >= -180 AND longitude <= 180", name="ck_map_point_longitude"),
    )


def downgrade():
    op.drop_table("map_point")
