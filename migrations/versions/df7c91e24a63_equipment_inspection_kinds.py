from alembic import op
import sqlalchemy as sa


revision = "df7c91e24a63"
down_revision = "ce971b458ad2"
branch_labels = None
depends_on = None

fields = ("requires_visual_inspection", "requires_operational_inspection", "requires_annual_inspection")
equipment = sa.table(
    "playground_equipment",
    sa.column("inspection_exempt", sa.Boolean()),
    sa.column("revision", sa.Integer()),
    sa.column("inventory_revision", sa.Integer()),
    *(sa.column(name, sa.Boolean()) for name in fields),
)


def upgrade():
    for name in fields:
        op.add_column(equipment.name, sa.Column(name, sa.Boolean(), nullable=False, server_default=sa.true()))
    op.add_column(equipment.name, sa.Column("inventory_revision", sa.Integer(), nullable=False, server_default="1"))
    op.execute(equipment.update().values(
        inventory_revision=equipment.c.revision,
        **{name: ~equipment.c.inspection_exempt for name in fields},
    ))
    op.drop_column(equipment.name, "inspection_exempt")


def downgrade():
    op.add_column(equipment.name, sa.Column("inspection_exempt", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.execute(equipment.update().values(
        inspection_exempt=sa.and_(*(~equipment.c[name] for name in fields)),
    ))
    for name in (*fields, "inventory_revision"):
        op.drop_column(equipment.name, name)
