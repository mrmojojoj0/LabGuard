"""Add administrator-managed installer uploads."""
from alembic import op
import sqlalchemy as sa


revision = "0021_file_uploads"
down_revision = "0020_camera_detection_evidence"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "file_uploads",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("original_filename", sa.String(length=255), nullable=False),
        sa.Column("stored_filename", sa.String(length=64), nullable=False),
        sa.Column("file_size", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("uploaded_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("uploaded_by", sa.Uuid(), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.CheckConstraint("status IN ('UPLOADED', 'EXPIRED', 'DELETED')",
                           name="ck_file_uploads_status"),
        sa.ForeignKeyConstraint(["uploaded_by"], ["administrators.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("stored_filename"),
    )
    op.create_index("ix_file_uploads_status_expires", "file_uploads", ["status", "expires_at"])
    op.create_index("ix_file_uploads_uploaded_at", "file_uploads", ["uploaded_at"])
    op.create_index("ix_file_uploads_uploaded_by", "file_uploads", ["uploaded_by"])


def downgrade() -> None:
    op.drop_index("ix_file_uploads_uploaded_by", table_name="file_uploads")
    op.drop_index("ix_file_uploads_uploaded_at", table_name="file_uploads")
    op.drop_index("ix_file_uploads_status_expires", table_name="file_uploads")
    op.drop_table("file_uploads")
