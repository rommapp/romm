"""Files in a platform's media folders that a rom shows ahead of provider art

Revision ID: 0174_rom_media_overrides
Revises: 0173_state_save_pairing
Create Date: 2026-12-21 00:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

revision = "0174_rom_media_overrides"
down_revision = "0173_state_save_pairing"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "rom_media_overrides",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("rom_id", sa.Integer(), nullable=False),
        sa.Column("media_type", sa.String(length=32), nullable=False),
        sa.Column("file_path", sa.String(length=1000), nullable=False),
        sa.Column("file_size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("last_modified", sa.Double(), nullable=False),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("updated_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["rom_id"], ["roms.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("rom_id", "media_type", name="uq_rom_media_overrides_type"),
        if_not_exists=True,
    )


def downgrade() -> None:
    op.drop_table("rom_media_overrides", if_exists=True)
