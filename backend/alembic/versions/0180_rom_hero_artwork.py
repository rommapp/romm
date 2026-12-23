"""Wide hero artwork: each ROM's source URL and stored file

Revision ID: 0180_rom_hero_artwork
Revises: 0179_drop_rom_user_note_columns
Create Date: 2026-12-30 00:00:00.000000

"""

from alembic import op

from utils.database import column_names
from utils.roms_columns import ensure_roms_columns

# revision identifiers, used by Alembic.
revision = "0180_rom_hero_artwork"
down_revision = "0179_drop_rom_user_note_columns"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # An earlier revision's `ensure_roms_columns` may have added the columns already.
    ensure_roms_columns(op.get_bind())


def downgrade() -> None:
    # MySQL has no DROP COLUMN IF EXISTS.
    present = column_names(op.get_bind(), "roms")
    with op.batch_alter_table("roms", schema=None) as batch_op:
        for column in ("url_hero", "path_hero"):
            if column in present:
                batch_op.drop_column(column)
