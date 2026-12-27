"""migrate asset file paths to include rom_id

Revision ID: 0040_migrate_assets_paths
Revises: 0039_add_retro_achievements
Create Date: 2025-05-14 18:10:23.522345
"""

from pathlib import Path

from alembic import op
from sqlalchemy.sql import text

from config import ASSETS_BASE_PATH
from logger.logger import log
from upgrade import files
from utils.database import is_postgresql

# revision identifiers, used by Alembic.
revision = "0040_migrate_assets_paths"
down_revision = "0039_add_retro_achievements"
branch_labels = None
depends_on = None


def _given_away(source: Path, folders: set[Path]) -> Path | None:
    """Where an older version of this migration left a file it took along.

    It moved a folder whole to one of the ROMs in it, and screenshots into a folder of
    the next ROM each time, one inside the other.
    """
    names = {folder.name for folder in folders if folder.parent == source.parent}
    nested = [
        place
        for name in names
        for place in (source.parent / name).rglob("*")
        if place.name == source.name
        and names.issuperset(place.relative_to(source.parent).parts[:-1])
    ]
    places = [*(folder / source.name for folder in sorted(folders)), *sorted(nested)]
    return next((place for place in places if place.is_file()), None)


def upgrade() -> None:
    conn = op.get_bind()

    # Table configuration: whether each table has an emulator column
    tables_with_emulator_column = {
        "saves": True,
        "states": True,
        "screenshots": False,
    }

    for table, has_emulator in tables_with_emulator_column.items():
        log.info(f"Processing table: {table}")

        # Database-specific LIKE clause
        like_clause = (
            "file_path NOT LIKE '%%/' || rom_id::text || '/%%'"
            if is_postgresql(conn)
            else "file_path NOT LIKE CONCAT('%/', rom_id, '/%')"
        )

        # Build query based on whether emulator exists
        select_cols = "id, file_path, file_name, rom_id"
        select_cols += ", emulator" if has_emulator else ""
        results = conn.execute(text(f"""
                SELECT {select_cols}
                FROM {table}
                WHERE {like_clause}
                ORDER BY id
            """)).fetchall()  # nosec B608

        moves: dict[Path, Path] = {}
        copies: list[tuple[Path, Path]] = []
        new_paths: list[tuple[int, str, Path]] = []
        wanted: list[tuple[Path, Path]] = []
        for row in results:
            old_path = row.file_path
            if not old_path or not row.rom_id or ".." in old_path.split("/"):
                continue  # Skip incomplete records
            old_path = old_path.strip("/")

            parts = old_path.split("/")
            try:
                user_id = parts[1]
                platform = parts[3]
            except IndexError:
                log.info(f"[{table}] Skipping malformed path: {old_path}")
                continue

            # Always include rom_id in the path
            path_parts = ["users", user_id, table, platform, str(row.rom_id)]
            if has_emulator and row.emulator:
                path_parts.append(row.emulator)
            new_path = "/".join(path_parts)

            # File by file, since the old folder holds other ROMs' assets too.
            source = Path(ASSETS_BASE_PATH, old_path, row.file_name)
            target = Path(ASSETS_BASE_PATH, new_path, row.file_name)
            new_paths.append((row.id, new_path, target))
            wanted.append((source, target))

        # An older version of this migration gave a shared folder to one of its ROMs.
        given: dict[Path, set[Path]] = {}
        for source, target in wanted:
            given.setdefault(source.parent, set()).add(target.parent)
        targets = {target for _, target in wanted}
        for source, target in wanted:
            if not source.exists() and not target.exists():
                source = _given_away(source, given[source.parent]) or source
            if source in moves:
                copies.append((moves[source], target))
            elif source in targets and source != target:
                copies.append((source, target))
            else:
                moves[source] = target

        files.move_all(moves.items())
        files.copy_all(copies)

        for item_id, new_path, target in new_paths:
            if not target.exists():
                log.warning(f"[{table}] No file at {target}, keeping its old path")
                continue
            conn.execute(
                text(f"""
                    UPDATE {table}
                    SET file_path = :new_path
                    WHERE id = :item_id
                """),  # nosec B608
                {"new_path": new_path, "item_id": item_id},
            )


def downgrade() -> None:
    # Optional: implement reverse logic if desired
    pass
