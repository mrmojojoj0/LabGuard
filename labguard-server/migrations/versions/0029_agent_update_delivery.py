"""Add client update metadata to existing file delivery records."""
from alembic import op
import sqlalchemy as sa


revision = "0029_agent_update_delivery"
down_revision = "0028_registry_gui_uninstall"
branch_labels = None
depends_on = None


def upgrade() -> None:
    upload_columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("file_uploads")}
    if "agent_version" not in upload_columns:
        with op.batch_alter_table("file_uploads") as batch:
            batch.add_column(sa.Column("agent_version", sa.String(length=50), nullable=True))

    delivery_columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("file_deliveries")}
    if "purpose" not in delivery_columns:
        with op.batch_alter_table("file_deliveries") as batch:
            batch.add_column(sa.Column("purpose", sa.String(length=20), nullable=False,
                                       server_default="FILE"))
            batch.create_check_constraint(
                "ck_file_deliveries_purpose", "purpose IN ('FILE', 'AGENT_UPDATE')")
    if "target_version" not in delivery_columns:
        with op.batch_alter_table("file_deliveries") as batch:
            batch.add_column(sa.Column("target_version", sa.String(length=50), nullable=True))


def downgrade() -> None:
    delivery_columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("file_deliveries")}
    if "target_version" in delivery_columns:
        with op.batch_alter_table("file_deliveries") as batch:
            batch.drop_column("target_version")
    if "purpose" in delivery_columns:
        with op.batch_alter_table("file_deliveries") as batch:
            batch.drop_constraint("ck_file_deliveries_purpose", type_="check")
            batch.drop_column("purpose")

    upload_columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("file_uploads")}
    if "agent_version" in upload_columns:
        with op.batch_alter_table("file_uploads") as batch:
            batch.drop_column("agent_version")
