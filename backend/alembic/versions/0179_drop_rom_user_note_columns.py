"""Drop the note columns that rom_notes replaced

Revision ID: 0179_drop_rom_user_note_columns
Revises: 0178_genre_source
Create Date: 2026-12-28 00:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

from utils.database import is_mysql_server

revision = "0179_drop_rom_user_note_columns"
down_revision = "0178_genre_source"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_column("rom_user", "note_raw_markdown", if_exists=True)
    op.drop_column("rom_user", "note_is_public", if_exists=True)


def downgrade() -> None:
    empty_text = sa.text("('')") if is_mysql_server(op.get_bind().dialect) else ""
    op.add_column(
        "rom_user",
        sa.Column(
            "note_raw_markdown", sa.Text(), nullable=True, server_default=empty_text
        ),
        if_not_exists=True,
    )
    op.add_column(
        "rom_user",
        sa.Column(
            "note_is_public",
            sa.Boolean(),
            nullable=True,
            server_default=sa.false(),
        ),
        if_not_exists=True,
    )
