"""Persist validated GUI installer interactions and pending human decisions."""
from alembic import op
import sqlalchemy as sa


revision = "0027_gui_interactions"
down_revision = "0026_live_system_inventory"
branch_labels = None
depends_on = None


def upgrade() -> None:
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("software_jobs")}
    if "installer_file_id" not in columns:
        with op.batch_alter_table("software_jobs") as batch:
            batch.add_column(sa.Column("installer_file_id", sa.Uuid(), nullable=True))
            batch.create_foreign_key(
                "fk_software_jobs_installer_file_id",
                "file_uploads",
                ["installer_file_id"],
                ["id"],
                ondelete="SET NULL",
            )
            batch.create_index(
                "ix_software_jobs_installer_file_id",
                ["installer_file_id"],
                unique=False,
            )

    from labguard_server.core.models import GuiInteractionRequest

    GuiInteractionRequest.metadata.create_all(
        bind=op.get_bind(),
        tables=[GuiInteractionRequest.__table__],
        checkfirst=True,
    )


def downgrade() -> None:
    from labguard_server.core.models import GuiInteractionRequest

    GuiInteractionRequest.metadata.drop_all(
        bind=op.get_bind(),
        tables=[GuiInteractionRequest.__table__],
        checkfirst=True,
    )
    # 0026 creates from current model metadata and may already own this column.
