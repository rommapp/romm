"""Repair what 0019 and 0040 damaged before they were fixed

- 0019 left screenshot lists that aren't JSON on ROMs without a name
- 0040 moved a folder shared by several ROMs to the first one, so the others' saves,
  states and screenshots pointed at files that weren't there

Revision ID: 0177_repair_old_upgrades
Revises: 0176_sigil_save_keys
Create Date: 2026-12-27 00:00:00.000000

"""

from collections import defaultdict
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from alembic import op

from config import ASSETS_BASE_PATH
from logger.logger import log
from upgrade import files
from utils.database import is_postgresql

revision = "0177_repair_old_upgrades"
down_revision = "0176_sigil_save_keys"
branch_labels = None
depends_on = None

roms = sa.table(
    "roms",
    sa.column("path_cover_s", sa.Text()),
    sa.column("path_cover_l", sa.Text()),
    sa.column("path_screenshots", sa.Text()),
)


def _repair_screenshot_lists(conn: sa.Connection) -> None:
    # The same ROMs' covers lost their path. A scan fetches both again.
    covers = {
        cover.name: sa.case((cover.like("%/cover/%"), cover), else_="")
        for cover in (roms.c.path_cover_s, roms.c.path_cover_l)
    }
    # In one update, since MariaDB checks a row's JSON whenever the row changes.
    conn.execute(
        sa.update(roms)
        .where(sa.func.json_valid(roms.c.path_screenshots) == 0)
        .values(path_screenshots="[]", **covers)
    )


def _sibling_folder(file_path: str, rom_id: int) -> tuple[Path, Path] | None:
    """Split `users/x/saves/snes/7/emulator` into what is above and below the ROM."""
    parts = Path(file_path).parts
    if len(parts) < 5 or parts[4] != str(rom_id) or ".." in parts:
        return None
    return Path(*parts[:4]), Path(*parts[5:])


def _repair_assets(conn: sa.Connection, name: str) -> None:
    table = sa.Table(name, sa.MetaData(), autoload_with=conn)
    columns = table.c
    root = Path(ASSETS_BASE_PATH)
    rows = conn.execute(
        sa.select(
            columns.id,
            columns.rom_id,
            columns.file_path,
            columns.file_name,
            columns.file_size_bytes,
        ).order_by(columns.id)
    ).all()
    owned = {root / row.file_path / row.file_name for row in rows}
    wanted: dict[Path, list[tuple[Any, Path]]] = defaultdict(list)
    for row in rows:
        target = root / row.file_path / row.file_name
        split = _sibling_folder(row.file_path, row.rom_id)
        if split is None or target.exists():
            continue
        above, below = split
        found = [
            path
            for folder in (root / above).glob("[0-9]*")
            if (path := folder / below / row.file_name).is_file()
            and path.stat().st_size == row.file_size_bytes
        ]
        if len(found) == 1:
            wanted[found[0]].append((row.id, target))

    copies: list[tuple[Path, Path]] = []
    moves: list[tuple[Path, Path]] = []
    for source, claims in wanted.items():
        targets = [target for _, target in claims]
        # A file with an owner stays, and the ROMs that shared it get a copy.
        if source not in owned:
            moves.append((source, targets.pop(0)))
        copies += [(source, target) for target in targets]
    files.copy_all(copies)
    files.move_all(moves)
    for claims in wanted.values():
        conn.execute(
            sa.update(table)
            .where(columns.id.in_([row_id for row_id, _ in claims]))
            .values(missing_from_fs=False)
        )
    if wanted:
        count = sum(len(claims) for claims in wanted.values())
        log.info(f"Found {count} {name} that an earlier upgrade had misplaced")


def upgrade() -> None:
    conn = op.get_bind()
    if not is_postgresql(conn):
        _repair_screenshot_lists(conn)
    for name in ("saves", "states", "screenshots"):
        _repair_assets(conn, name)


def downgrade() -> None:
    pass
