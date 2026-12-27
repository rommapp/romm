"""Migrate resources and create collections table

Revision ID: 0022_collections
Revises: 0021_rom_user
Create Date: 2024-07-01 23:23:39.090219

"""

import json
from pathlib import Path

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

from config import RESOURCES_BASE_PATH
from upgrade import files
from utils.database import CustomJSON

# revision identifiers, used by Alembic.
revision = "0022_collections"
down_revision = "0021_rom_user"
branch_labels = None
depends_on = None


def _prefixed(path: str) -> str:
    """The path under `roms/`, where an earlier try may have put it already."""
    return path if path.startswith("roms/") else f"roms/{path}"


def upgrade() -> None:
    # Doing first the resources migration to avoid orphan collections table if migration fails
    connection = op.get_bind()
    roms = connection.execute(
        sa.text(
            "SELECT id, name, platform_id, path_cover_s, path_cover_l, path_screenshots FROM roms"
        )
    ).fetchall()

    resources = Path(RESOURCES_BASE_PATH)
    roms_folder = resources / "roms"
    roms_folder.mkdir(parents=True, exist_ok=True)
    files.move_all(
        (folder, roms_folder / folder.name)
        for folder in list(resources.iterdir())
        if folder.is_dir()
        and folder.name not in ("roms", "lost+found")
        and not folder.name.startswith(files.HOLDING_PREFIX)
    )

    # Update paths for each rom
    for rom in roms:
        path_cover_s = rom.path_cover_s
        path_cover_l = rom.path_cover_l
        path_screenshots = rom.path_screenshots

        # Add "roms/" prefix to path_cover_s and path_cover_l
        if path_cover_s:
            path_cover_s = _prefixed(path_cover_s)
        if path_cover_l:
            path_cover_l = _prefixed(path_cover_l)

        # Add "roms/" prefix to each path in path_screenshots
        if path_screenshots:
            try:
                path_screenshots_list = json.loads(path_screenshots)
                path_screenshots_list = [
                    _prefixed(path) for path in path_screenshots_list
                ]
                path_screenshots = json.dumps(path_screenshots_list)
            except json.JSONDecodeError:
                pass

        # Update the database with the new paths
        connection.execute(
            sa.text(
                "UPDATE roms SET path_cover_s = :path_cover_s, path_cover_l = :path_cover_l, path_screenshots = :path_screenshots WHERE id = :id"
            ),
            {
                "path_cover_s": path_cover_s,
                "path_cover_l": path_cover_l,
                "path_screenshots": path_screenshots,
                "id": rom.id,
            },
        )

    inspector = inspect(connection)
    if not inspector.has_table("collections"):
        op.create_table(
            "collections",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("name", sa.String(length=400), nullable=False),
            sa.Column("description", sa.Text(), nullable=True),
            sa.Column("path_cover_l", sa.String(length=1000), nullable=True),
            sa.Column("path_cover_s", sa.String(length=1000), nullable=True),
            sa.Column("url_cover", sa.Text(), nullable=True),
            sa.Column("roms", CustomJSON(), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("is_public", sa.Boolean(), nullable=False),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.text("now()"),
                nullable=False,
            ),
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                server_default=sa.text("now()"),
                nullable=False,
            ),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
            if_not_exists=True,
        )

    with op.batch_alter_table("rom_user", schema=None) as batch_op:
        batch_op.alter_column(
            "is_main_sibling",
            existing_type=sa.Boolean(),
            nullable=True,
        )


def downgrade() -> None:
    with op.batch_alter_table("rom_user", schema=None) as batch_op:
        batch_op.alter_column(
            "is_main_sibling",
            existing_type=sa.Boolean(),
            nullable=False,
        )

    op.drop_table("collections", if_exists=True)
