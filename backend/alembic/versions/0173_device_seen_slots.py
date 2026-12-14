"""Add device_seen_slots table

Revision ID: 0173_device_seen_slots
Revises: 0172_roms_search_table
Create Date: 2026-12-13 00:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

from utils.database import exact_collation

# revision identifiers, used by Alembic.
revision = "0173_device_seen_slots"
down_revision = "0172_roms_search_table"
branch_labels = None
depends_on = None

ROM_INDEX_NAME = "ix_device_seen_slots_rom_id"


def upgrade() -> None:
    op.create_table(
        "device_seen_slots",
        sa.Column("device_id", sa.String(length=255), nullable=False),
        sa.Column("rom_id", sa.Integer(), nullable=False),
        sa.Column(
            "slot",
            sa.String(length=255, collation=exact_collation(op.get_bind())),
            nullable=False,
        ),
        sa.Column(
            "emulator",
            sa.String(length=50, collation=exact_collation(op.get_bind())),
            nullable=False,
        ),
        sa.Column(
            "file_extension",
            sa.String(length=100, collation=exact_collation(op.get_bind())),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.ForeignKeyConstraint(["device_id"], ["devices.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["rom_id"], ["roms.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint(
            "device_id", "rom_id", "slot", "emulator", "file_extension"
        ),
        if_not_exists=True,
    )
    op.create_index(
        ROM_INDEX_NAME,
        "device_seen_slots",
        ["rom_id"],
        unique=False,
        if_not_exists=True,
    )


def downgrade() -> None:
    op.drop_table("device_seen_slots", if_exists=True)
