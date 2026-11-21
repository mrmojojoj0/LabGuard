"""Repair file upload checksum column on databases with schema drift.

The original file upload revision included sha256, but some installations
already recorded that revision before the column was added to its migration.
"""
from alembic import op
import sqlalchemy as sa


revision = "0023_repair_file_upload_sha256"
down_revision = "0022_file_deliveries"
branch_labels = None
depends_on = None


def upgrade() -> None:
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("file_uploads")}
    if "sha256" not in columns:
        # Existing uploads are backfilled lazily from their stored files before
        # delivery. Null keeps this repair safe for installations with old rows.
        op.add_column("file_uploads", sa.Column("sha256", sa.String(length=64), nullable=True))


def downgrade() -> None:
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("file_uploads")}
    if "sha256" in columns:
        op.drop_column("file_uploads", "sha256")
