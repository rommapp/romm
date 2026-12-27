"""Refactor resource storage

Revision ID: 0019_resources_refactor
Revises: 0018_firmware
Create Date: 2024-05-05 11:20:54.243980

"""

import json
from pathlib import Path
from typing import Any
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
        # The first ROM of each platform and name, by the name of its old folder.
        self.first: dict[tuple[str, str], str] = {}

    def _places(self, path: str, folder: str) -> tuple[Path, str] | None:
        """The file behind a path such as `snes/Some%20Name/cover/big.png`, and its new path."""
        # Its own folder names say where a file is: a scan filed it under the
        # platform's slug, an edit under the name of the platform's folder.
        place = path.partition("?")[0]
        parts = place.rsplit("/", 2)
        source = self.root / unquote(place)
        if (
            len(parts) != 3
            or parts[1] not in KINDS
            or ".." in source.parts
            or not source.is_relative_to(self.root)
        ):
            return None
        return source, f"{folder}/{parts[1]}/{parts[2]}"

    def plan(self, path: str, folder: str) -> None:
        places = self._places(path, folder)
        if places is None:
            return
        source, target = places[0], self.root / places[1]
        if not source.exists():
            # An older version of this migration moved a shared folder whole.
            platform, _, _ = folder.partition("/")
            first = self.first.get((platform, source.parents[1].name))
            moved = self.root / f"{first}/{source.parent.name}/{source.name}"
            if first and first != folder and moved.is_file():
                self.copies.append((moved, target))
                return
        if source in self.moves:
            self.copies.append((self.moves[source], target))
        else:
            self.moves[source] = target

    def carry_out(self) -> None:
        files.move_all(self.moves.items())
        files.copy_all(self.copies)

    def renumbered(self, path: str, folder: str) -> str:
        """The new path once its file is there. Until then, the old one."""
        places = self._places(path, folder)
        if places is None or not (self.root / places[1]).exists():
            return path
        _, mark, query = path.partition("?")
        return f"{places[1]}{mark}{query}"

    def all_moved(self) -> bool:
        return not any(source.exists() for source in self.moves)


def _screenshots(rom: sa.Row[Any]) -> list[str]:
    paths = rom.path_screenshots
    if isinstance(paths, str):
        paths = json.loads(paths or "[]")
    return [path for path in paths or [] if isinstance(path, str)]


def upgrade() -> None:
    connection = op.get_bind()
    platforms = connection.execute(
        sa.text("SELECT id, slug, fs_slug FROM platforms")
    ).all()
    roms = connection.execute(
        sa.text(
            "SELECT id, name, platform_id, path_cover_s, path_cover_l, path_screenshots FROM roms ORDER BY id"
        )
    ).all()

    resources = Resources()
    for rom in roms:
        folder = f"{rom.platform_id}/{rom.id}"
        resources.first.setdefault((str(rom.platform_id), rom.name or ""), folder)
    for rom in roms:
        for path in (rom.path_cover_s, rom.path_cover_l, *_screenshots(rom)):
            resources.plan(path or "", f"{rom.platform_id}/{rom.id}")
    resources.carry_out()

    for rom in roms:
        folder = f"{rom.platform_id}/{rom.id}"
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
                    [resources.renumbered(path, folder) for path in _screenshots(rom)]
                ),
            },
        )

    if not resources.all_moved():
        return
    # A platform folder can be a number, like the ones just made, which have to stay.
    numbered = {str(platform.id) for platform in platforms}
    for name in {name for p in platforms for name in (p.slug, p.fs_slug) if name}:
        if name not in numbered:
            files.remove(resources.root / name, resources.root)


def downgrade() -> None:
    pass
