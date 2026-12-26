"""Old migrations over data that real libraries hold."""

import json
import os
import subprocess
import sys
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

BACKEND = Path(__file__).parents[2]

type Migrate = Callable[[str], None]


@pytest.fixture
def migrate(database: sa.Engine, tmp_path: Path) -> Migrate:
    environment = os.environ | {
        "DB_NAME": str(database.url.database),
        "ROMM_BASE_PATH": str(tmp_path),
    }

    def to(revision: str) -> None:
        run = subprocess.run(  # nosec B603
            [sys.executable, "-m", "alembic", "upgrade", revision],
            cwd=BACKEND,
            env=environment,
            capture_output=True,
            text=True,
        )
        assert run.returncode == 0, run.stderr[-3000:]

    return to


def _filler(column: sa.Column[Any]) -> Any:
    match column.type:
        case sa.Enum(enums=[first, *_]):
            return first
        case sa.Boolean():
            return False
        case sa.Integer() | sa.Numeric():
            return 0
        case sa.JSON():
            return []
        case _:
            return ""


def _insert(database: sa.Engine, table_name: str, /, **values: Any) -> None:
    table = sa.Table(table_name, sa.MetaData(), autoload_with=database)
    for column in table.columns:
        required = not column.nullable and column.server_default is None
        if required and not column.primary_key and column.name not in values:
            values[column.name] = _filler(column)
        # MariaDB's JSON is a text column.
        value = values.get(column.name)
        if isinstance(value, list) and not isinstance(column.type, sa.JSON):
            values[column.name] = json.dumps(value)
    with database.begin() as conn:
        conn.execute(sa.insert(table).values(values))


def _rows(database: sa.Engine, query: str) -> list[tuple[Any, ...]]:
    with database.connect() as conn:
        return [tuple(row) for row in conn.execute(sa.text(query))]


@pytest.fixture
def duplicates(database: sa.Engine, migrate: Migrate) -> sa.Engine:
    """One user, and one file listed as ROMs 1 and 2."""
    migrate("0090_roms_sibling_cover_index")
    _insert(database, "users", username="ada")
    _insert(database, "platforms", slug="p", fs_slug="p", name="p")
    for _ in range(2):
        _insert(database, "roms", platform_id=1, fs_path="roms/p", fs_name="x.zip")
    return database


@pytest.mark.parametrize(
    ("kept", "other"),
    [("Boss", "Boss"), ("Boss", "boss "), ("Café", "Cafe"), ("Boss", "Boss (2)")],
)
def test_merging_duplicate_roms_keeps_both_notes(
    duplicates: sa.Engine, migrate: Migrate, kept: str, other: str
) -> None:
    for rom_id, title in ((1, kept), (2, other)):
        note = {"rom_id": rom_id, "user_id": 1, "title": title}
        _insert(duplicates, "rom_notes", content=f"note {rom_id}", **note)

    migrate("0091_unique_platform_fs_name")

    notes = _rows(duplicates, "SELECT rom_id, content FROM rom_notes ORDER BY content")
    assert notes == [(1, "note 1"), (1, "note 2")]


def test_merging_duplicate_roms_combines_what_a_user_set(
    duplicates: sa.Engine, migrate: Migrate
) -> None:
    older = {"rating": 7, "backlogged": True, "note_raw_markdown": "secret"}
    newer = {"note_is_public": True, "note_raw_markdown": ""}
    for rom_id, row in ((1, older), (2, newer)):
        day = datetime(2024, rom_id, 1)
        _insert(duplicates, "rom_user", rom_id=rom_id, user_id=1, updated_at=day, **row)
    _insert(duplicates, "saves", rom_id=2, user_id=1, file_name="x.sav")

    migrate("0091_unique_platform_fs_name")

    merged = _rows(
        duplicates,
        "SELECT rom_id, rating, backlogged, note_raw_markdown FROM rom_user",
    )
    assert [(rom, rating, bool(b), note) for rom, rating, b, note in merged] == [
        (1, 7, True, "")
    ], "a private note must not turn public"
    assert _rows(duplicates, "SELECT rom_id FROM saves") == [(1,)]


def test_covers_follow_their_stored_path(
    database: sa.Engine, migrate: Migrate, tmp_path: Path
) -> None:
    migrate("0018_firmware")
    _insert(database, "platforms", slug="genesis", fs_slug="megadrive", name="G")
    covers = {
        1: "genesis/Some%20Game/cover/big.png",
        2: "genesis/Some%20Game/cover/big.png",
        3: "megadrive/Edited/cover/big.png?ts=1",
        4: "genesis/Missing/cover/big.png",
    }
    for path in covers.values():
        _insert(
            database,
            "roms",
            platform_id=1,
            path_cover_l=path,
            path_screenshots=[],
        )
    resources = tmp_path / "resources"
    for folder in ("genesis/Some Game", "megadrive/Edited"):
        cover = resources / folder / "cover/big.png"
        cover.parent.mkdir(parents=True)
        cover.write_text(folder)

    migrate("0019_resources_refactor")

    stored = dict(_rows(database, "SELECT id, path_cover_l FROM roms"))
    assert stored == {
        1: "1/1/cover/big.png",
        2: "1/2/cover/big.png",
        3: "1/3/cover/big.png?ts=1",
        4: covers[4],
    }
    found = [
        (resources / stored[rom].partition("?")[0]).read_text() for rom in (1, 2, 3)
    ]
    assert found == ["genesis/Some Game", "genesis/Some Game", "megadrive/Edited"]


def test_file_lists_with_missing_details_are_carried_over(
    database: sa.Engine, migrate: Migrate
) -> None:
    migrate("0032_longer_fs_fields")
    _insert(database, "platforms", slug="p", fs_slug="p", name="p")
    files = [
        {"filename": "a.bin", "size": 5, "last_modified": None},
        {"filename": "b.bin", "size": None},
        {"filename": None, "size": 1},
    ]
    _insert(database, "roms", platform_id=1, files=files)
    migrate("0033_rom_file_and_hashes")

    query = "SELECT file_name, file_size_bytes, last_modified FROM rom_files ORDER BY 1"
    assert _rows(database, query) == [("a.bin", 5, None), ("b.bin", 0, None)]
