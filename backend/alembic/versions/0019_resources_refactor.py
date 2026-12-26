"""Refactor resource storage

Revision ID: 0019_resources_refactor
Revises: 0018_firmware
Create Date: 2024-05-05 11:20:54.243980

"""

import json
from pathlib import Path
from urllib.parse import unquote

import sqlalchemy as sa
from alembic import op

from config import RESOURCES_BASE_PATH
from upgrade import files

# revision identifiers, used by Alembic.
revision = "0019_resources_refactor"
down_revision = "0018_firmware"
branch_labels = None
depends_on = None


KINDS = ("cover", "screenshots")


class Resources:
    """Where each stored path leads on disk, and the numbered folder it goes to."""

    def __init__(self) -> None:
        self.root = Path(RESOURCES_BASE_PATH)
        self.moves: dict[Path, Path] = {}
        # Entries of one platform and name shared their files, so others get a copy.
        self.copies: list[tuple[Path, Path]] = []

    def renumbered(self, path: str, folder: str) -> str:
        """The new form of a stored path such as `snes/Some%20Name/cover/big.png`."""
        place, _, query = path.partition("?")
        # Its own folder names say where a file is: a scan filed it under the
        # platform's slug, an edit under the name of the platform's folder.
        parts = place.rsplit("/", 2)
        if len(parts) != 3 or parts[1] not in KINDS:
            return path
        source = self.root / unquote(place)
        if ".." in source.parts or not source.is_relative_to(self.root):
            return path
        new = f"{folder}/{parts[1]}/{parts[2]}"
        target = self.root / new
        if source in self.moves:
            self.copies.append((self.moves[source], target))
        else:
            self.moves[source] = target
        return f"{new}?{query}" if query else new


def upgrade() -> None:
    connection = op.get_bind()
    platforms = connection.execute(
        sa.text("SELECT id, slug, fs_slug FROM platforms")
    ).all()
    roms = connection.execute(
        sa.text(
            "SELECT id, platform_id, path_cover_s, path_cover_l, path_screenshots FROM roms"
        )
    ).all()

    resources = Resources()
    for rom in roms:
        folder = f"{rom.platform_id}/{rom.id}"
        screenshots = rom.path_screenshots
        if isinstance(screenshots, str):
            screenshots = json.loads(screenshots or "[]")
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
                "path_cover_s": resources.renumbered(rom.path_cover_s or "", folder),
                "path_cover_l": resources.renumbered(rom.path_cover_l or "", folder),
                "path_screenshots": json.dumps(
                    [
                        resources.renumbered(path, folder)
                        for path in screenshots or []
                        if isinstance(path, str)
                    ]
                ),
            },
        )

    files.move_all(resources.moves.items())
    files.copy_all(resources.copies)
    # A platform folder can be a number, like the ones just made, which have to stay.
    numbered = {str(platform.id) for platform in platforms}
    for name in {name for p in platforms for name in (p.slug, p.fs_slug) if name}:
        if name not in numbered:
            files.remove(resources.root / name, resources.root)


def downgrade() -> None:
    pass
