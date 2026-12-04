import sqlalchemy as sa
from alembic import op

revision = "ab26c4d8e0f1"
down_revision = "4e8c6a9d2b71"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "playground_equipment_type",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name"),
    )
    op.create_table(
        "playground",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("public_id", sa.String(length=36), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("economic_unit_erp_id", sa.Integer(), nullable=False),
        sa.Column("building_erp_id", sa.Integer(), nullable=True),
        sa.Column("address", sa.String(length=500), nullable=True),
        sa.Column("location", sa.Text(), nullable=True),
        sa.Column("latitude", sa.Float(), nullable=True),
        sa.Column("longitude", sa.Float(), nullable=True),
        sa.Column("active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("revision", sa.Integer(), server_default="1", nullable=False),
        sa.Column("site_revision", sa.Integer(), server_default="1", nullable=False),
        sa.Column("created_by_user_id", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"],
            ["user_account.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("public_id"),
    )
    with op.batch_alter_table("playground", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_playground_building_erp_id"),
            ["building_erp_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_playground_economic_unit_erp_id"),
            ["economic_unit_erp_id"],
            unique=False,
        )

    op.create_table(
        "playground_equipment",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("public_id", sa.String(length=36), nullable=False),
        sa.Column("playground_id", sa.Integer(), nullable=False),
        sa.Column("equipment_type_id", sa.Integer(), nullable=False),
        sa.Column("identifier", sa.String(length=100), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("manufacturer", sa.String(length=255), nullable=True),
        sa.Column("model", sa.String(length=255), nullable=True),
        sa.Column("serial_number", sa.String(length=255), nullable=True),
        sa.Column("location", sa.Text(), nullable=True),
        sa.Column("documentation_reference", sa.Text(), nullable=True),
        sa.Column("commissioning_reference", sa.Text(), nullable=True),
        sa.Column(
            "status", sa.String(length=30), server_default="planned", nullable=False
        ),
        sa.Column("installed_on", sa.Date(), nullable=True),
        sa.Column("active_from", sa.Date(), nullable=True),
        sa.Column("removed_on", sa.Date(), nullable=True),
        sa.Column("revision", sa.Integer(), server_default="1", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["equipment_type_id"],
            ["playground_equipment_type.id"],
        ),
        sa.ForeignKeyConstraint(
            ["playground_id"],
            ["playground.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "playground_id", "identifier", name="uq_playground_equipment_identifier"
        ),
        sa.UniqueConstraint("public_id"),
    )
    with op.batch_alter_table("playground_equipment", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_playground_equipment_playground_id"),
            ["playground_id"],
            unique=False,
        )

    op.create_table(
        "playground_equipment_profile",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("equipment_type_id", sa.Integer(), nullable=False),
        sa.Column("inspection_kind", sa.String(length=30), nullable=False),
        sa.Column("template_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["equipment_type_id"],
            ["playground_equipment_type.id"],
        ),
        sa.ForeignKeyConstraint(
            ["template_id"],
            ["safety_inspection_template.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "equipment_type_id",
            "inspection_kind",
            "template_id",
            name="uq_playground_equipment_profile",
        ),
    )
    with op.batch_alter_table("safety_inspection_group", schema=None) as batch_op:
        batch_op.add_column(sa.Column("playground_id", sa.Integer(), nullable=True))
        batch_op.add_column(
            sa.Column("inspection_kind", sa.String(length=30), nullable=True)
        )
        batch_op.create_index(
            batch_op.f("ix_safety_inspection_group_playground_id"),
            ["playground_id"],
            unique=False,
        )
        batch_op.create_unique_constraint(
            "uq_playground_inspection_plan", ["playground_id", "inspection_kind"]
        )
        batch_op.create_foreign_key(
            "fk_safety_inspection_group_playground_id",
            "playground",
            ["playground_id"],
            ["id"],
        )

    with op.batch_alter_table("safety_inspection_job", schema=None) as batch_op:
        batch_op.add_column(sa.Column("playground_id", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("parent_job_id", sa.Integer(), nullable=True))
        batch_op.add_column(
            sa.Column(
                "scope_key",
                sa.String(length=80),
                server_default="regular",
                nullable=False,
            )
        )
        batch_op.add_column(
            sa.Column("scope_version", sa.Integer(), server_default="1", nullable=False)
        )
        batch_op.add_column(
            sa.Column("scope_locked_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch_op.add_column(sa.Column("scope_data", sa.JSON(), nullable=True))
        batch_op.alter_column(
            "object_erp_id", existing_type=sa.INTEGER(), nullable=True
        )
        batch_op.create_index(
            batch_op.f("ix_safety_inspection_job_parent_job_id"),
            ["parent_job_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_safety_inspection_job_playground_id"),
            ["playground_id"],
            unique=False,
        )
        batch_op.create_unique_constraint(
            "uq_playground_job_scope",
            ["group_id", "playground_id", "period_start", "scope_key"],
        )
        batch_op.create_foreign_key(
            "fk_safety_inspection_job_playground_id",
            "playground",
            ["playground_id"],
            ["id"],
        )
        batch_op.create_foreign_key(
            "fk_safety_inspection_job_parent_job_id",
            "safety_inspection_job",
            ["parent_job_id"],
            ["id"],
        )

    with op.batch_alter_table("safety_inspection_result", schema=None) as batch_op:
        batch_op.add_column(sa.Column("equipment_id", sa.Integer(), nullable=True))
        batch_op.add_column(
            sa.Column("equipment_label", sa.String(length=255), nullable=True)
        )
        batch_op.add_column(sa.Column("excluded_reason", sa.Text(), nullable=True))
        batch_op.drop_constraint(
            batch_op.f("uq_safety_inspection_result_item"), type_="unique"
        )
        batch_op.create_unique_constraint(
            "uq_safety_inspection_result_item", ["job_id", "item_key"]
        )
        batch_op.create_index(
            batch_op.f("ix_safety_inspection_result_equipment_id"),
            ["equipment_id"],
            unique=False,
        )
        batch_op.create_foreign_key(
            "fk_safety_inspection_result_equipment_id",
            "playground_equipment",
            ["equipment_id"],
            ["id"],
        )

    with op.batch_alter_table("safety_inspection_template", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "usage", sa.String(length=20), server_default="plan", nullable=False
            )
        )

    with op.batch_alter_table("commission") as batch_op:
        batch_op.add_column(sa.Column("playground_id", sa.Integer(), nullable=True))
        batch_op.add_column(
            sa.Column("playground_equipment_id", sa.Integer(), nullable=True)
        )
        batch_op.create_foreign_key(
            "fk_commission_playground_id", "playground", ["playground_id"], ["id"]
        )
        batch_op.create_foreign_key(
            "fk_commission_playground_equipment_id",
            "playground_equipment",
            ["playground_equipment_id"],
            ["id"],
        )
        batch_op.create_index("ix_commission_playground_id", ["playground_id"])
        batch_op.create_index(
            "ix_commission_playground_equipment_id", ["playground_equipment_id"]
        )


def downgrade():
    if (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT COUNT(*) FROM safety_inspection_job WHERE playground_id IS NOT NULL"
            )
        )
        .scalar()
    ):
        raise RuntimeError(
            "Die Rücknahme würde Spielplatz-Prüfnachweise verlieren und wurde abgebrochen."
        )
    with op.batch_alter_table("commission") as batch_op:
        batch_op.drop_constraint(
            "fk_commission_playground_equipment_id", type_="foreignkey"
        )
        batch_op.drop_constraint("fk_commission_playground_id", type_="foreignkey")
        batch_op.drop_index("ix_commission_playground_equipment_id")
        batch_op.drop_index("ix_commission_playground_id")
        batch_op.drop_column("playground_equipment_id")
        batch_op.drop_column("playground_id")

    with op.batch_alter_table("safety_inspection_template", schema=None) as batch_op:
        batch_op.drop_column("usage")

    with op.batch_alter_table("safety_inspection_result", schema=None) as batch_op:
        batch_op.drop_constraint(
            "fk_safety_inspection_result_equipment_id", type_="foreignkey"
        )
        batch_op.drop_index(batch_op.f("ix_safety_inspection_result_equipment_id"))
        batch_op.drop_constraint("uq_safety_inspection_result_item", type_="unique")
        batch_op.create_unique_constraint(
            batch_op.f("uq_safety_inspection_result_item"),
            ["job_id", "template_item_id"],
        )
        batch_op.drop_column("excluded_reason")
        batch_op.drop_column("equipment_label")
        batch_op.drop_column("equipment_id")

    with op.batch_alter_table("safety_inspection_job", schema=None) as batch_op:
        batch_op.drop_constraint(
            "fk_safety_inspection_job_parent_job_id", type_="foreignkey"
        )
        batch_op.drop_constraint(
            "fk_safety_inspection_job_playground_id", type_="foreignkey"
        )
        batch_op.drop_constraint("uq_playground_job_scope", type_="unique")
        batch_op.drop_index(batch_op.f("ix_safety_inspection_job_playground_id"))
        batch_op.drop_index(batch_op.f("ix_safety_inspection_job_parent_job_id"))
        batch_op.alter_column(
            "object_erp_id", existing_type=sa.INTEGER(), nullable=False
        )
        batch_op.drop_column("scope_data")
        batch_op.drop_column("scope_locked_at")
        batch_op.drop_column("scope_version")
        batch_op.drop_column("scope_key")
        batch_op.drop_column("parent_job_id")
        batch_op.drop_column("playground_id")

    with op.batch_alter_table("safety_inspection_group", schema=None) as batch_op:
        batch_op.drop_constraint(
            "fk_safety_inspection_group_playground_id", type_="foreignkey"
        )
        batch_op.drop_constraint("uq_playground_inspection_plan", type_="unique")
        batch_op.drop_index(batch_op.f("ix_safety_inspection_group_playground_id"))
        batch_op.drop_column("inspection_kind")
        batch_op.drop_column("playground_id")

    op.drop_table("playground_equipment_profile")
    with op.batch_alter_table("playground_equipment", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_playground_equipment_playground_id"))

    op.drop_table("playground_equipment")
    with op.batch_alter_table("playground", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_playground_economic_unit_erp_id"))
        batch_op.drop_index(batch_op.f("ix_playground_building_erp_id"))

    op.drop_table("playground")
    op.drop_table("playground_equipment_type")
