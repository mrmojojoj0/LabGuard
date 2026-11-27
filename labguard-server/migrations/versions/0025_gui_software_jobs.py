"""Link approved GUI installer catalog entries to uploaded files and jobs."""
from alembic import op
import sqlalchemy as sa


revision = "0025_gui_software_jobs"
down_revision = "0024_software_ai_knowledge"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table("software_catalog_packages") as batch_op:
            batch_op.add_column(sa.Column("installer_file_id", sa.Uuid(), nullable=True))
            batch_op.create_foreign_key("fk_software_catalog_installer_file", "file_uploads",
                ["installer_file_id"], ["id"], ondelete="SET NULL")
            batch_op.create_index("ix_software_catalog_packages_installer_file_id", ["installer_file_id"])
        with op.batch_alter_table("software_jobs") as batch_op:
            batch_op.add_column(sa.Column("gui_target_json", sa.Text(), nullable=True))
        with op.batch_alter_table("file_deliveries") as batch_op:
            batch_op.add_column(sa.Column("software_job_id", sa.Uuid(), nullable=True))
            batch_op.create_foreign_key("fk_file_deliveries_software_job", "software_jobs",
                ["software_job_id"], ["id"], ondelete="SET NULL")
            batch_op.create_index("ix_file_deliveries_software_job_id", ["software_job_id"])
    else:
        op.add_column("software_catalog_packages", sa.Column("installer_file_id", sa.Uuid(), nullable=True))
        op.create_foreign_key("fk_software_catalog_installer_file", "software_catalog_packages",
            "file_uploads", ["installer_file_id"], ["id"], ondelete="SET NULL")
        op.create_index("ix_software_catalog_packages_installer_file_id", "software_catalog_packages", ["installer_file_id"])
        op.add_column("software_jobs", sa.Column("gui_target_json", sa.Text(), nullable=True))
        op.add_column("file_deliveries", sa.Column("software_job_id", sa.Uuid(), nullable=True))
        op.create_foreign_key("fk_file_deliveries_software_job", "file_deliveries",
            "software_jobs", ["software_job_id"], ["id"], ondelete="SET NULL")
        op.create_index("ix_file_deliveries_software_job_id", "file_deliveries", ["software_job_id"])


def downgrade() -> None:
    op.drop_index("ix_file_deliveries_software_job_id", table_name="file_deliveries")
    op.drop_constraint("fk_file_deliveries_software_job", "file_deliveries", type_="foreignkey")
    op.drop_column("file_deliveries", "software_job_id")
    op.drop_column("software_jobs", "gui_target_json")
    op.drop_index("ix_software_catalog_packages_installer_file_id", table_name="software_catalog_packages")
    op.drop_constraint("fk_software_catalog_installer_file", "software_catalog_packages", type_="foreignkey")
    op.drop_column("software_catalog_packages", "installer_file_id")
