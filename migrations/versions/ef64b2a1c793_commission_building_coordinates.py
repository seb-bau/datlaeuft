from alembic import op


revision = "ef64b2a1c793"
down_revision = "ce3127f48b06"
branch_labels = None
depends_on = None


def upgrade():
    source = """
        FROM wowi_building AS building
        WHERE building.erp_id = COALESCE(
            (SELECT unit_building.erp_id
             FROM wowi_use_unit AS unit
             JOIN wowi_building AS unit_building ON unit_building.id = unit.building_id
             WHERE unit.erp_id = commission.use_unit_id AND unit.active AND unit_building.active),
            commission.building_erp_id
        )
        AND building.active
        AND building.latitude BETWEEN -90 AND 90
        AND building.longitude BETWEEN -180 AND 180
    """
    op.execute(f"""
        UPDATE commission
        SET latitude = (SELECT building.latitude {source}),
            longitude = (SELECT building.longitude {source})
        WHERE deleted_at IS NULL AND local_status <> 'deleted'
          AND (latitude IS NULL OR longitude IS NULL)
          AND EXISTS (SELECT 1 {source})
    """)


def downgrade():
    pass
