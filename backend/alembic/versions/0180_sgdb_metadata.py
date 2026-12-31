"""Metadata of each ROM's SteamGridDB match

Revision ID: 0180_sgdb_metadata
Revises: 0179_drop_rom_user_note_columns
Create Date: 2026-12-30 00:00:00.000000

"""

from alembic import op

from utils.database import column_names
from utils.roms_columns import ensure_roms_columns

# revision identifiers, used by Alembic.
revision = "0180_sgdb_metadata"
down_revision = "0179_drop_rom_user_note_columns"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # An earlier revision's `ensure_roms_columns` may have added the column already.
    ensure_roms_columns(op.get_bind())


def downgrade() -> None:
    # MySQL has no DROP COLUMN IF EXISTS.
    if "sgdb_metadata" in column_names(op.get_bind(), "roms"):
        op.drop_column("roms", "sgdb_metadata")
