"""Add temporary and reusable software/GUI decision knowledge."""
from alembic import op
import sqlalchemy as sa


revision = "0024_software_ai_knowledge"
down_revision = "0023_repair_file_upload_sha256"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "software_command_knowledge",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("normalized_command", sa.String(512), nullable=False),
        sa.Column("original_command", sa.String(1000), nullable=False),
        sa.Column("operation", sa.String(16), nullable=False),
        sa.Column("structured_command_json", sa.Text(), nullable=False),
        sa.Column("validation_status", sa.String(16), nullable=False),
        sa.Column("catalog_package_id", sa.Uuid(), nullable=True),
        sa.Column("usage_count", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("valid_until", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["catalog_package_id"], ["software_catalog_packages.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("normalized_command"),
    )
    op.create_index("ix_software_command_knowledge_normalized_command", "software_command_knowledge", ["normalized_command"])
    op.create_index("ix_software_command_knowledge_validation_status", "software_command_knowledge", ["validation_status"])
    op.create_index("ix_software_command_knowledge_catalog_package_id", "software_command_knowledge", ["catalog_package_id"])
    op.create_index("ix_software_command_knowledge_valid_until", "software_command_knowledge", ["valid_until"])

    op.create_table(
        "temporary_software_commands",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("requested_by", sa.Uuid(), nullable=True),
        sa.Column("original_command", sa.String(1000), nullable=False),
        sa.Column("normalized_command", sa.String(512), nullable=False),
        sa.Column("result_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["requested_by"], ["administrators.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_temporary_software_commands_requested_by", "temporary_software_commands", ["requested_by"])
    op.create_index("ix_temporary_software_commands_normalized_command", "temporary_software_commands", ["normalized_command"])
    op.create_index("ix_temporary_software_commands_expiry", "temporary_software_commands", ["expires_at"])

    op.create_table(
        "gui_action_knowledge",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("context_json", sa.Text(), nullable=False),
        sa.Column("action_json", sa.Text(), nullable=False),
        sa.Column("validation_status", sa.String(16), nullable=False),
        sa.Column("success_count", sa.Integer(), nullable=False),
        sa.Column("failure_count", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("valid_until", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("fingerprint"),
    )
    op.create_index("ix_gui_action_knowledge_fingerprint", "gui_action_knowledge", ["fingerprint"])
    op.create_index("ix_gui_action_knowledge_validation_status", "gui_action_knowledge", ["validation_status"])
    op.create_index("ix_gui_action_knowledge_valid_until", "gui_action_knowledge", ["valid_until"])


def downgrade() -> None:
    op.drop_index("ix_gui_action_knowledge_valid_until", table_name="gui_action_knowledge")
    op.drop_index("ix_gui_action_knowledge_validation_status", table_name="gui_action_knowledge")
    op.drop_index("ix_gui_action_knowledge_fingerprint", table_name="gui_action_knowledge")
    op.drop_table("gui_action_knowledge")
    op.drop_index("ix_temporary_software_commands_expiry", table_name="temporary_software_commands")
    op.drop_index("ix_temporary_software_commands_normalized_command", table_name="temporary_software_commands")
    op.drop_index("ix_temporary_software_commands_requested_by", table_name="temporary_software_commands")
    op.drop_table("temporary_software_commands")
    op.drop_index("ix_software_command_knowledge_valid_until", table_name="software_command_knowledge")
    op.drop_index("ix_software_command_knowledge_catalog_package_id", table_name="software_command_knowledge")
    op.drop_index("ix_software_command_knowledge_validation_status", table_name="software_command_knowledge")
    op.drop_index("ix_software_command_knowledge_normalized_command", table_name="software_command_knowledge")
    op.drop_table("software_command_knowledge")
