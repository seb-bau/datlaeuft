import sqlalchemy as sa
from alembic import op

revision = "9d53f8b2c160"
down_revision = "8c42e7a9b051"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "external_charge",
        sa.Column("invoice_id", sa.Integer(), sa.ForeignKey("invoice.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("supplier_name", sa.String(255)),
        sa.Column("invoice_number", sa.String(160)),
        sa.Column("gross_amount", sa.Numeric(14, 2)),
        sa.Column("service_date", sa.Date()),
        sa.Column("purpose", sa.Text()),
        sa.Column("original_filename", sa.String(255)),
        sa.Column("source_dms_id", sa.String(255)),
        sa.Column("source_hostname", sa.String(255)),
        sa.Column("source_repository", sa.String(255)),
        sa.Column("source_properties", sa.JSON()),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_index("ix_external_charge_invoice_number", "external_charge", ["invoice_number"])
    op.create_index("ix_external_charge_source_dms_id", "external_charge", ["source_dms_id"])


def downgrade():
    connection = op.get_bind()
    if connection.execute(sa.text("SELECT COUNT(*) FROM invoice WHERE invoice_kind = 'external_charge'")).scalar():
        raise RuntimeError("Vor dem Zurücksetzen müssen vorhandene Weiterbelastungen gesichert und entfernt werden.")
    op.drop_table("external_charge")
