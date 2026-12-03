"""Persist selected registry identities for GUI uninstall jobs."""
from alembic import op
import sqlalchemy as sa


revision = "0028_registry_gui_uninstall"
down_revision = "0027_gui_interactions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("software_jobs")}
    if "gui_target_json" not in columns:
        with op.batch_alter_table("software_jobs") as batch:
            batch.add_column(sa.Column("gui_target_json", sa.Text(), nullable=True))


def downgrade() -> None:
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("software_jobs")}
    if "gui_target_json" in columns:
        with op.batch_alter_table("software_jobs") as batch:
            batch.drop_column("gui_target_json")
