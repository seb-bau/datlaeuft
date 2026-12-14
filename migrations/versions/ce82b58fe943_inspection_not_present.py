from alembic import op
import sqlalchemy as sa


revision = "ce82b58fe943"
down_revision = "ab47c3d95e22"
branch_labels = None
depends_on = None


def _set_item_nullable(nullable):
    table = "safety_inspection_template_item"
    default = None if nullable else sa.true()
    if op.get_bind().dialect.name == "sqlite":
        op.add_column(table, sa.Column("new_allow_not_present", sa.Boolean(), nullable=nullable, server_default=default))
        op.execute("UPDATE safety_inspection_template_item SET new_allow_not_present = allow_not_present")
        op.drop_column(table, "allow_not_present")
        op.alter_column(table, "new_allow_not_present", new_column_name="allow_not_present")
    else:
        op.alter_column(table, "allow_not_present", existing_type=sa.Boolean(), nullable=nullable, server_default=default)


def upgrade():
    op.add_column(
        "safety_inspection_template",
        sa.Column("allow_not_present", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    _set_item_nullable(True)
    op.execute("UPDATE safety_inspection_template_item SET allow_not_present = NULL WHERE allow_not_present = TRUE")


def downgrade():
    op.execute("""
        UPDATE safety_inspection_template_item SET allow_not_present = (
            SELECT t.allow_not_present FROM safety_inspection_template AS t
            JOIN safety_inspection_template_version AS v ON v.template_id = t.id
            WHERE v.id = safety_inspection_template_item.template_version_id
        ) WHERE allow_not_present IS NULL
    """)
    _set_item_nullable(False)
    op.drop_column("safety_inspection_template", "allow_not_present")
