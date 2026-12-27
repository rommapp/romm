"""migrate asset file paths to include rom_id

Revision ID: 0040_migrate_assets_paths
Revises: 0039_add_retro_achievements
Create Date: 2025-05-14 18:10:23.522345
"""

import os
import shutil
from collections import Counter
from typing import Any

from alembic import op
from sqlalchemy import Row
from sqlalchemy.sql import text

from config import ASSETS_BASE_PATH
from logger.logger import log
from utils.database import is_postgresql

# revision identifiers, used by Alembic.
revision = "0040_migrate_assets_paths"
down_revision = "0039_add_retro_achievements"
branch_labels = None
depends_on = None


def _file(row: Row[Any]) -> str:
    return f"{row.file_path.rstrip('/')}/{row.file_name}"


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
        select_cols = "id, file_path, file_name, rom_id" + (
            ", emulator" if has_emulator else ""
        )
        results = conn.execute(text(f"""
                SELECT {select_cols}
                FROM {table}
                WHERE {like_clause}
                ORDER BY id
            """)).fetchall()  # nosec B608

        # Each ROM that shares a file gets a copy, and the last one takes the original.
        rows_left = Counter(_file(row) for row in results)
        still_used: set[str] = set()
        copied: set[str] = set()
        for row in results:
            file = _file(row)
            rows_left[file] -= 1
            item_id = row.id
            old_path = row.file_path
            rom_id = row.rom_id
            emulator = row.emulator if has_emulator else None

            if not old_path or not rom_id:
                continue  # Skip incomplete records

            parts = old_path.split("/")
            try:
                user_id = parts[1]
                platform = parts[3]
            except IndexError:
                log.info(f"[{table}] Skipping malformed path: {old_path}")
                continue

            # A name with folders in it could reach another user's files.
            if row.file_name in ("", ".", "..") or "/" in row.file_name:
                log.warning(f"[{table}] Skipping unsafe file name: {row.file_name}")
                continue

            # Always include rom_id in the path
            path_parts = ["users", user_id, table, platform, str(rom_id)]
            if emulator:
                path_parts.append(emulator)
            new_path = "/".join(path_parts)

            # Several ROMs can share one folder, so each file is moved on its own.
            old_abs = os.path.join(
                ASSETS_BASE_PATH, *old_path.split("/"), row.file_name
            )
            new_abs = os.path.join(
                ASSETS_BASE_PATH, *new_path.split("/"), row.file_name
            )

            try:
                os.makedirs(os.path.dirname(new_abs), exist_ok=True)

                if not os.path.exists(old_abs):
                    log.info(f"[{table}] Old path does not exist: {old_abs}")
                elif new_abs not in copied and os.path.exists(new_abs):
                    log.info(
                        f"[{table}] Skipped {old_abs}: a file already exists at {new_abs}"
                    )
                    still_used.add(file)
                    continue
                elif rows_left[file] or file in still_used:
                    if new_abs not in copied:
                        shutil.copy2(old_abs, new_abs)
                        copied.add(new_abs)
                        log.info(f"[{table}] Copied: {old_abs} -> {new_abs}")
                else:
                    os.rename(old_abs, new_abs)
                    log.info(f"[{table}] Moved: {old_abs} -> {new_abs}")
            except Exception as e:
                log.error(f"[{table}] Error moving {old_abs} to {new_abs}: {e}")
                still_used.add(file)
                continue

            # Update DB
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
