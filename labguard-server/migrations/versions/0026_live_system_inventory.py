"""Final-release baseline schema.

This squashed revision creates the persistent schema for fresh installations.
Telemetry, peripheral snapshots, and installed-software inventory are session-only
and are intentionally excluded. The revision ID stays at the former head so an
already-migrated 0026 database remains recognized as current.
"""
from alembic import op


revision = "0026_live_system_inventory"
down_revision = None
branch_labels = None
depends_on = None


def _persistent_tables():
    from labguard_server.core import models
    from labguard_server.core.db import Base

    return [table for table in Base.metadata.sorted_tables
            if table.name not in models.SESSION_ONLY_TABLES]


def upgrade() -> None:
    from labguard_server.core import models  # noqa: F401
    from labguard_server.core.db import Base

    Base.metadata.create_all(bind=op.get_bind(), tables=_persistent_tables(), checkfirst=False)


def downgrade() -> None:
    from labguard_server.core import models  # noqa: F401
    from labguard_server.core.db import Base

    Base.metadata.drop_all(bind=op.get_bind(), tables=_persistent_tables(), checkfirst=False)
