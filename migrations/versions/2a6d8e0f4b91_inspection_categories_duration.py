from alembic import op
import sqlalchemy as sa


revision = "2a6d8e0f4b91"
down_revision = "1f7c9a2d4b68"
branch_labels = None
depends_on = None


def upgrade():
    categories = op.create_table(
        "safety_inspection_category",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(120), nullable=False, unique=True),
    )
    connection = op.get_bind()
    connection.execute(categories.insert(), [{"name": "Allgemein"}, {"name": "Spielplatz"}])
    general_id = connection.execute(sa.select(categories.c.id).where(categories.c.name == "Allgemein")).scalar_one()
    playground_id = connection.execute(sa.select(categories.c.id).where(categories.c.name == "Spielplatz")).scalar_one()

    with op.batch_alter_table("safety_inspection_template") as batch:
        batch.add_column(sa.Column("category_id", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("requires_duration", sa.Boolean(), nullable=False, server_default=sa.false()))

    templates = sa.table("safety_inspection_template", sa.column("id"), sa.column("name"), sa.column("category_id"))
    groups = sa.table("safety_inspection_group", sa.column("template_id"), sa.column("playground_id"))
    profiles = sa.table("playground_equipment_profile", sa.column("template_id"))
    connection.execute(templates.update().values(category_id=general_id))
    connection.execute(templates.update().where(sa.or_(
        sa.func.lower(templates.c.name).like("%spielpl%"),
        templates.c.id.in_(sa.select(groups.c.template_id).where(groups.c.playground_id.isnot(None))),
        templates.c.id.in_(sa.select(profiles.c.template_id)),
    )).values(category_id=playground_id))

    with op.batch_alter_table("safety_inspection_template") as batch:
        batch.alter_column("category_id", existing_type=sa.Integer(), nullable=False)
        batch.create_foreign_key("fk_inspection_template_category", "safety_inspection_category", ["category_id"], ["id"], ondelete="RESTRICT")
        batch.create_index("ix_safety_inspection_template_category_id", ["category_id"])

    with op.batch_alter_table("safety_inspection_job") as batch:
        batch.add_column(sa.Column("duration_minutes", sa.Integer()))
        batch.create_check_constraint("ck_safety_inspection_duration", "duration_minutes BETWEEN 1 AND 1440")


def downgrade():
    with op.batch_alter_table("safety_inspection_job") as batch:
        batch.drop_constraint("ck_safety_inspection_duration", type_="check")
        batch.drop_column("duration_minutes")
    with op.batch_alter_table("safety_inspection_template") as batch:
        batch.drop_index("ix_safety_inspection_template_category_id")
        batch.drop_constraint("fk_inspection_template_category", type_="foreignkey")
        batch.drop_column("category_id")
        batch.drop_column("requires_duration")
    op.drop_table("safety_inspection_category")
