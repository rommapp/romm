"""Refactor resource storage

Revision ID: 0019_resources_refactor
Revises: 0018_firmware
Create Date: 2024-05-05 11:20:54.243980

"""

from pathlib import Path
from urllib.parse import quote

import sqlalchemy as sa
from alembic import op

from config import RESOURCES_BASE_PATH
from upgrade import files

# revision identifiers, used by Alembic.
revision = "0019_resources_refactor"
down_revision = "0018_firmware"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Get the database connection
    connection = op.get_bind()

    # Fetch all entries from the roms table
    platforms = connection.execute(
        sa.text("select id, fs_slug from platforms")
    ).fetchall()
    platform_map = {platform.id: platform.fs_slug for platform in platforms}

    roms = connection.execute(
        sa.text(
            "SELECT id, name, platform_id, path_cover_s, path_cover_l, path_screenshots FROM roms"
        )
    ).fetchall()

    resources = Path(RESOURCES_BASE_PATH)
    moves: dict[Path, Path] = {}
    # ROMs of one name shared a folder, so all but the first get a copy.
    twins: list[tuple[Path, Path]] = []
    for rom in roms:
        fs_slug = platform_map.get(rom.platform_id, "")
        old_folder, new_folder = "", f"{rom.platform_id}/{rom.id}/"
        if fs_slug and rom.name and ".." not in rom.name.split("/"):
            old_folder = f"{fs_slug}/{rom.name}/"
            source, target = resources / old_folder, resources / new_folder
            if source in moves:
                twins.append((moves[source], target))
            else:
                moves[source] = target

        def renumbered(
            path: str | None,
            old: str = old_folder and f"{fs_slug}/{quote(rom.name or '')}/",
            new: str = new_folder,
        ) -> str | None:
            return path.replace(old, new) if path and old else path

        connection.execute(
            sa.text("""
                UPDATE roms
                SET path_cover_s = :path_cover_s,
                    path_cover_l = :path_cover_l,
                    path_screenshots = :path_screenshots
                WHERE id = :id
            """),
            {
                "id": rom.id,
                "path_cover_s": renumbered(rom.path_cover_s),
                "path_cover_l": renumbered(rom.path_cover_l),
                "path_screenshots": renumbered(rom.path_screenshots),
            },
        )

    files.move_all(moves.items())
    files.copy_all(
        (path, target / path.relative_to(source))
        for source, target in twins
        for path in source.rglob("*")
    )
    # A platform folder can be a number, like the ones just made, which have to stay.
    numbered = {str(platform.id) for platform in platforms}
    for platform in platforms:
        if platform.fs_slug and platform.fs_slug not in numbered:
            files.remove(resources / platform.fs_slug, resources)


def downgrade() -> None:
    pass
