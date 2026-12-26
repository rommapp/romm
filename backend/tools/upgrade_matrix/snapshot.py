"""Reads everything a database and its files hold, in a form that compares across releases."""

import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import sqlalchemy as sa
from tools.upgrade_matrix.fill import DERIVED_TABLES, JSON_COLUMNS

type Row = dict[str, Any]
type Key = tuple[Any, ...]

INVALID_JSON = "invalid JSON:"
# Tables whose rows each name one file under /romm/assets.
STORED_FILES = ("saves", "states", "screenshots", "memory_card_versions")
# Columns naming a file under /romm/resources.
RESOURCE_COLUMNS = {
    "roms": ("path_cover_s", "path_cover_l", "path_manual"),
    "collections": ("path_cover_s", "path_cover_l"),
}


@dataclass
class Snapshot:
    tables: dict[str, dict[Key, Row]]
    # (table, key, what) to the digest of the file it names, None when it is not there.
    files: dict[tuple[str, Key, str], str | None]


def _plain(column: str, value: Any) -> Any:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, uuid.UUID):
        return value.hex
    if isinstance(value, datetime):
        aware = value.replace(tzinfo=UTC) if value.tzinfo is None else value
        return aware.astimezone(UTC).replace(tzinfo=None, microsecond=0).isoformat()
    if column in JSON_COLUMNS and isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return f"{INVALID_JSON} {value}"
    return value


def _digest(root: Path, relative: str) -> str | None:
    # Old releases stored some of these paths URL-encoded, which the browser decodes.
    for candidate in (relative, unquote(relative)):
        path = root / candidate
        try:
            if path.is_file():
                return hashlib.sha256(path.read_bytes()).hexdigest()[:16]
        except OSError:
            continue
    return None


def take(engine: sa.Engine, romm: Path) -> Snapshot:
    meta = sa.MetaData()
    meta.reflect(engine)
    tables: dict[str, dict[Key, Row]] = {}
    with engine.connect() as conn:
        for name, table in meta.tables.items():
            if name in DERIVED_TABLES:
                continue
            columns = [c for c in table.columns if c.computed is None]
            keys = [c.name for c in table.primary_key.columns] or [
                c.name for c in columns
            ]
            rows: dict[Key, Row] = {}
            for record in conn.execute(sa.select(*columns)).mappings():
                row = {c.name: _plain(c.name, record[c.name]) for c in columns}
                rows[tuple(row[key] for key in keys)] = row
            tables[name] = rows
    return Snapshot(tables, _files(tables, romm))


def _files(
    tables: dict[str, dict[Key, Row]], romm: Path
) -> dict[tuple[str, Key, str], str | None]:
    files: dict[tuple[str, Key, str], str | None] = {}
    assets, resources = romm / "assets", romm / "resources"
    for table in STORED_FILES:
        for key, row in tables.get(table, {}).items():
            files[table, key, "file"] = _digest(
                assets, f"{row['file_path']}/{row['file_name']}"
            )
    for key, row in tables.get("users", {}).items():
        if row["avatar_path"]:
            files["users", key, "avatar_path"] = _digest(assets, row["avatar_path"])
    for table, columns in RESOURCE_COLUMNS.items():
        for key, row in tables.get(table, {}).items():
            for column in columns:
                if row.get(column):
                    files[table, key, column] = _digest(resources, row[column])
    for key, row in tables.get("roms", {}).items():
        paths = row["path_screenshots"]
        for index, path in enumerate(paths if isinstance(paths, list) else []):
            files["roms", key, f"path_screenshots[{index}]"] = _digest(resources, path)
    return files
