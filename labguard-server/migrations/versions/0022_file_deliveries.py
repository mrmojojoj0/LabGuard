"""Track administrator-requested file delivery to selected devices."""
from alembic import op
import sqlalchemy as sa


revision = "0022_file_deliveries"
down_revision = "0021_file_uploads"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "file_deliveries",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("file_upload_id", sa.Uuid(), nullable=False),
        sa.Column("device_id", sa.Uuid(), nullable=False),
        sa.Column("requested_by", sa.Uuid(), nullable=True),
        sa.Column("capability_hash", sa.String(length=64), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("result_code", sa.String(length=64), nullable=True),
        sa.Column("target_path", sa.String(length=512), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('PENDING', 'TRANSFERRING', 'DELIVERED', 'FAILED', 'EXPIRED')",
            name="ck_file_deliveries_status"),
        sa.ForeignKeyConstraint(["file_upload_id"], ["file_uploads.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["device_id"], ["devices.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["requested_by"], ["administrators.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("capability_hash"),
    )
    op.create_index("ix_file_deliveries_file_upload_id", "file_deliveries", ["file_upload_id"])
    op.create_index("ix_file_deliveries_device_id", "file_deliveries", ["device_id"])
    op.create_index("ix_file_deliveries_device_status", "file_deliveries", ["device_id", "status"])
    op.create_index("ix_file_deliveries_upload_created", "file_deliveries", ["file_upload_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_file_deliveries_upload_created", table_name="file_deliveries")
    op.drop_index("ix_file_deliveries_device_status", table_name="file_deliveries")
    op.drop_index("ix_file_deliveries_device_id", table_name="file_deliveries")
    op.drop_index("ix_file_deliveries_file_upload_id", table_name="file_deliveries")
    op.drop_table("file_deliveries")
