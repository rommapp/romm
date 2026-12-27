"""Migrations that an older release left half applied.

MariaDB and MySQL commit each schema change, so the version still names the revision
before while some of the migration is there. PostgreSQL rolls all of it back.
"""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from tests.upgrade.test_old_migrations import _insert, _rows
from tests.upgrade.test_old_migrations import migrate as migrate

from config import ROMM_DB_DRIVER

pytestmark = pytest.mark.skipif(
    ROMM_DB_DRIVER == "postgresql", reason="PostgreSQL rolls a failed migration back"
)

type Migrate = Callable[[str], None]


def _run(database: sa.Engine, *statements: str) -> None:
    with database.begin() as conn:
        for statement in statements:
            conn.execute(sa.text(statement))


def _forget(database: sa.Engine, revision: str) -> None:
    """Leave the database as if the newest migration never got to record itself."""
    _run(database, f"UPDATE alembic_version SET version_num = '{revision}'")


def _contents(database: sa.Engine) -> dict[str, Any]:
    names = sa.inspect(database).get_table_names()
    return {
        name: (
            sorted(c["name"] for c in sa.inspect(database).get_columns(name)),
            sorted(map(repr, _rows(database, f"SELECT * FROM {name}"))),
        )
        for name in names
    }


@pytest.fixture
def fill(database: sa.Engine, migrate: Migrate) -> Callable[[str], None]:
    """Fills a database at a revision with one user, one platform and two ROMs."""

    def at(revision: str) -> None:
        migrate(revision)
        _insert(database, "users", username="ada")
        _insert(database, "platforms", slug="p", fs_slug="p", name="p")
        columns = {c["name"] for c in sa.inspect(database).get_columns("roms")}
        rom: dict[str, Any] = {}
        if "platform_id" in columns:
            rom |= {"platform_id": 1}
        if "platform_slug" in columns:
            rom |= {"platform_slug": "p", "file_size": 2, "file_size_units": "KB"}
        if "region" in columns:
            rom |= {"region": "EU"}
        if "files" in columns:
            listed = [{"filename": "a.bin", "size": 3}, {"filename": "b.bin"}]
            rom |= {"files": listed, "multi": True}
        if revision == "0021_rom_user":
            rom |= {"path_cover_l": "1/1/cover/big.png"}
            rom |= {"path_screenshots": ["1/1/screenshots/0.jpg"]}
        prefix = "file" if "file_name" in columns else "fs"
        for name in ("x.zip", "y.zip"):
            rom |= {f"{prefix}_name": name, f"{prefix}_path": "roms/p"}
            _insert(database, "roms", **rom)
        if "rom_notes" in sa.inspect(database).get_table_names():
            _insert(database, "rom_notes", rom_id=1, user_id=1, raw_markdown="note")
        if "roms" in _columns(database, "collections"):
            _insert(database, "collections", name="c", user_id=1, roms=[1, 2, 2])

    return at


def _columns(database: sa.Engine, table: str) -> set[str]:
    inspector = sa.inspect(database)
    if not inspector.has_table(table):
        return set()
    return {column["name"] for column in inspector.get_columns(table)}


@pytest.mark.parametrize(
    ("before", "revision"),
    [
        ("0011_drop_has_cover", "0012_add_regions_languages"),
        ("0013_upgrade_file_extension", "0014_asset_files"),
        ("0019_resources_refactor", "0020_created_and_updated"),
        ("0020_created_and_updated", "0021_rom_user"),
        ("0032_longer_fs_fields", "0033_rom_file_and_hashes"),
        ("0033_rom_file_and_hashes", "0034_virtual_collections_db_view"),
    ],
)
def test_a_migration_that_never_recorded_itself_changes_nothing_again(
    database: sa.Engine,
    migrate: Migrate,
    fill: Callable[[str], None],
    before: str,
    revision: str,
) -> None:
    fill(before)
    migrate(revision)
    finished = _contents(database)

    _forget(database, before)
    migrate(revision)

    assert _contents(database) == finished


def test_files_copied_before_a_stop_are_not_listed_twice(
    database: sa.Engine, migrate: Migrate, fill: Callable[[str], None]
) -> None:
    fill("0032_longer_fs_fields")
    migrate("0033_rom_file_and_hashes")
    listed = _rows(database, "SELECT rom_id, file_name FROM rom_files ORDER BY 1, 2")
    # Back to right after the first rename, with the list the files came from.
    _forget(database, "0032_longer_fs_fields")
    _run(
        database,
        "ALTER TABLE roms ADD COLUMN files JSON, ADD COLUMN multi BOOLEAN",
        "ALTER TABLE roms RENAME COLUMN fs_path TO file_path",
    )

    migrate("0033_rom_file_and_hashes")

    assert [name for _, name in listed] == ["a.bin", "b.bin"] * 2
    assert (
        _rows(database, "SELECT rom_id, file_name FROM rom_files ORDER BY 1, 2")
        == listed
    )
    assert {"fs_path", "fs_name"} <= _columns(database, "roms")
    assert not {"files", "multi", "file_path"} & _columns(database, "roms")


def test_platforms_without_any_key_get_their_new_one(
    database: sa.Engine, migrate: Migrate, fill: Callable[[str], None]
) -> None:
    fill("0013_upgrade_file_extension")
    _run(
        database,
        "ALTER TABLE roms DROP FOREIGN KEY fk_platform_roms",
        "ALTER TABLE platforms DROP PRIMARY KEY",
    )

    migrate("0014_asset_files")

    assert sa.inspect(database).get_pk_constraint("platforms")[
        "constrained_columns"
    ] == ["id"]
    assert _rows(database, "SELECT platform_id, file_size_bytes FROM roms") == [
        (1, 2048),
        (1, 2048),
    ]


def test_covers_moved_before_a_stop_keep_one_prefix(
    database: sa.Engine,
    migrate: Migrate,
    fill: Callable[[str], None],
    tmp_path: Path,
) -> None:
    fill("0021_rom_user")
    cover = tmp_path / "resources/roms/1/1/cover/big.png"
    cover.parent.mkdir(parents=True)
    cover.write_text("cover")
    _run(
        database,
        "UPDATE roms SET path_cover_l = CONCAT('roms/', path_cover_l) WHERE id = 1",
    )

    migrate("0022_collections")

    rows = _rows(database, "SELECT path_cover_l, path_screenshots FROM roms")
    assert [(path, json.loads(shots)) for path, shots in rows] == [
        ("roms/1/1/cover/big.png", ["roms/1/1/screenshots/0.jpg"])
    ] * 2
    assert cover.exists()


def test_roms_that_shared_a_moved_folder_get_their_screenshots(
    database: sa.Engine, migrate: Migrate, tmp_path: Path
) -> None:
    migrate("0018_firmware")
    _insert(database, "platforms", slug="p", fs_slug="p", name="p")
    for number in (0, 1):
        shots = [f"p/Game/screenshots/{number}.jpg"]
        _insert(database, "roms", platform_id=1, name="Game", path_screenshots=shots)
        # The older version of the migration gave the whole folder to the first ROM.
        file = tmp_path / f"resources/1/1/screenshots/{number}.jpg"
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(str(number))

    migrate("0019_resources_refactor")

    for rom_id, paths in _rows(database, "SELECT id, path_screenshots FROM roms"):
        [path] = json.loads(paths)
        assert path == f"1/{rom_id}/screenshots/{rom_id - 1}.jpg"
        assert (tmp_path / "resources" / path).read_text() == str(rom_id - 1)


def test_assets_an_older_version_took_along_are_found(
    database: sa.Engine, migrate: Migrate, tmp_path: Path
) -> None:
    migrate("0039_add_retro_achievements")
    _insert(database, "users", username="ada")
    _insert(database, "platforms", slug="p", fs_slug="p", name="p")
    for rom_id in (1, 2, 3):
        _insert(database, "roms", platform_id=1, fs_name=f"{rom_id}.zip")
        asset = {"rom_id": rom_id, "user_id": 1, "file_name": f"{rom_id}.x"}
        saves, shots = "users/ada/saves/p/core", "users/ada/screenshots/p"
        _insert(database, "saves", file_path=saves, emulator="core", **asset)
        _insert(database, "screenshots", file_path=shots, **asset)
    # Folders went to one ROM whole, screenshots on into each next one's.
    left = [f"users/ada/saves/p/1/core/{rom_id}.x" for rom_id in (1, 2, 3)]
    left += [f"users/ada/screenshots/p/3/2/1/{rom_id}.x" for rom_id in (1, 2, 3)]
    for path in left:
        file = tmp_path / "assets" / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(file.stem)

    migrate("0040_migrate_assets_paths")

    for table, folder in (("saves", "{}/core"), ("screenshots", "{}")):
        rows = _rows(database, f"SELECT rom_id, file_path, file_name FROM {table}")
        assert len(rows) == 3
        for rom_id, path, name in rows:
            assert path == f"users/ada/{table}/p/{folder.format(rom_id)}"
            assert (tmp_path / "assets" / path / name).read_text() == str(rom_id)
