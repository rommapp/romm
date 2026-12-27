import json
from collections.abc import Callable, Iterator
from pathlib import Path
from unittest.mock import patch

import alembic.config
import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from alembic.util import CommandError

from utils.alembic_sqlite import BASELINE_REVISION, sqlite_migration
from utils.sqlite_dialect import DRIVER_NAME
from utils.sqlite_rebuild import UnsafeRebuildError, rebuild_table

HEAD = ScriptDirectory.from_config(
    alembic.config.Config("alembic.ini")
).get_current_head()

type Rows = dict[str, list[dict[str, object]]]


def _alembic(*argv: str) -> None:
    alembic.config.main(argv=["--raiseerr", *argv])


@pytest.fixture
def database(tmp_path: Path) -> Iterator[sa.Engine]:
    path = tmp_path / "romm.db"
    engine = sa.create_engine(sa.URL.create(DRIVER_NAME, database=str(path)))
    with (
        patch("utils.database.ROMM_DB_DRIVER", "sqlite"),
        patch("utils.database.DB_SQLITE_PATH", str(path)),
    ):
        yield engine
    engine.dispose()


@pytest.fixture
def old_library(database: sa.Engine) -> sa.Engine:
    _alembic("upgrade", BASELINE_REVISION)
    with database.begin() as conn:
        _fill(conn)
    return database


def _insert(conn: sa.Connection, table: str, **values: object) -> None:
    required = {
        column.name: "" if column.type.startswith("VARCHAR") else 0
        for column in conn.exec_driver_sql(f"PRAGMA table_xinfo({table})")
        if column.notnull and column.dflt_value is None and not column.pk
    }
    encoded = {
        name: json.dumps(value) if isinstance(value, dict | list) else value
        for name, value in (required | values).items()
    }
    conn.exec_driver_sql(
        f"INSERT INTO {table} ({', '.join(encoded)}) "  # nosec B608
        f"VALUES ({', '.join('?' * len(encoded))})",
        tuple(encoded.values()),
    )


def _fill(conn: sa.Connection) -> None:
    _insert(conn, "platforms", id=1, slug="n64", fs_slug="n64", name="Nintendo 64")
    _insert(conn, "users", id=1, username="admin", role="ADMIN", enabled=1)
    for rom_id in range(1, 6):
        _insert(
            conn,
            "roms",
            id=rom_id,
            platform_id=1,
            igdb_id=1000 + rom_id,
            name=f"Game {rom_id}",
            name_sort_key=f"game {rom_id}",
            fs_name=f"Game {rom_id}.zip",
            fs_name_no_tags=f"Game {rom_id}",
            fs_name_no_ext=f"Game {rom_id}",
            fs_extension="zip",
            fs_path="n64/roms",
            full_path_hash=f"{rom_id:064}",
            fs_size_bytes=rom_id,
            search_titles=f"\x1f game {rom_id}\x1f",
            regions=["USA"],
            igdb_metadata={
                "genres": ["Puzzle, with commas (and brackets)", "Tetris' heir"],
                "first_release_date": 911606400,
                "total_rating": "80.5",
            },
            ss_metadata={"genres": ["Strategy"]},
        )
        _insert(
            conn,
            "rom_files",
            id=rom_id,
            rom_id=rom_id,
            file_name=f"Game {rom_id}.zip",
            file_path="n64/roms",
            file_size_bytes=rom_id,
        )
        _insert(conn, "rom_user", id=rom_id, rom_id=rom_id, user_id=1, rating=7)
        _insert(
            conn,
            "rom_notes",
            id=rom_id,
            rom_id=rom_id,
            user_id=1,
            title="Tips",
            content="Jump",
        )
        _insert(conn, "rom_sibling_groups", rom_id=rom_id, group_id=1)


def _rows(engine: sa.Engine) -> Rows:
    with engine.connect() as conn:
        inspector = sa.inspect(conn)
        names = [*inspector.get_table_names(), "virtual_collections", "sibling_roms"]
        return {
            name: [
                {k: v for k, v in row.items() if k not in ("created_at", "updated_at")}
                for row in conn.exec_driver_sql(
                    f"SELECT * FROM {name}"  # nosec B608
                ).mappings()
            ]
            for name in names
            if name != "alembic_version"
        }


def _assert_kept(before: Rows, after: Rows) -> None:
    for table, rows in before.items():
        assert len(after[table]) == len(rows), table
        for old, new in zip(rows, after[table], strict=True):
            shared = old.keys() & new.keys()
            assert {k: new[k] for k in shared} == {k: old[k] for k in shared}, table


def _schema(engine: sa.Engine) -> dict[tuple[str, str], object]:
    with engine.connect() as conn:
        rows = conn.exec_driver_sql(
            "SELECT type, name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
        ).all()
        return {
            (kind, name): (
                {
                    tuple(column)[1:]
                    for column in conn.exec_driver_sql(f"PRAGMA table_xinfo({name})")
                }
                if kind == "table"
                else sql
            )
            for kind, name, sql in rows
        }


def _version(engine: sa.Engine) -> str | None:
    with engine.connect() as conn:
        version: str | None = conn.exec_driver_sql(
            "SELECT version_num FROM alembic_version"
        ).scalar()
        return version


def _is_sound(engine: sa.Engine) -> bool:
    with engine.connect() as conn:
        return (
            conn.exec_driver_sql("PRAGMA integrity_check").scalar() == "ok"
            and not conn.exec_driver_sql("PRAGMA foreign_key_check").all()
        )


def _migrate(engine: sa.Engine, change: Callable[[Operations], object]) -> None:
    with engine.connect() as conn, sqlite_migration(conn):
        with Operations.context(MigrationContext.configure(conn)) as op:
            change(op)


def test_a_new_database_starts_at_the_baseline_and_reaches_head(database: sa.Engine):
    _alembic("upgrade", "head")

    assert _version(database) == HEAD


def test_an_upgrade_keeps_every_row_of_an_older_library(old_library: sa.Engine):
    before = _rows(old_library)
    assert before["virtual_collections"]
    assert before["sibling_roms"]

    _alembic("upgrade", "head")

    assert _version(old_library) == HEAD
    _assert_kept(before, _rows(old_library))
    assert _is_sound(old_library)


def test_an_upgraded_library_has_the_schema_of_a_new_one(
    old_library: sa.Engine, tmp_path: Path
):
    _alembic("upgrade", "head")
    upgraded = _schema(old_library)

    path = tmp_path / "new.db"
    with patch("utils.database.DB_SQLITE_PATH", str(path)):
        _alembic("upgrade", "head")
    new = sa.create_engine(sa.URL.create(DRIVER_NAME, database=str(path)))

    assert upgraded == _schema(new)
    assert sum(kind == "trigger" for kind, _ in upgraded) == 8
    assert sum(kind == "view" for kind, _ in upgraded) == 3
    new.dispose()


def test_an_upgraded_library_reads_the_new_providers(old_library: sa.Engine):
    _alembic("upgrade", "head")

    with old_library.begin() as conn:
        conn.exec_driver_sql(
            "UPDATE roms SET genre_source = 'ss_metadata' WHERE id = 1"
        )
        conn.exec_driver_sql(
            "UPDATE roms SET ifdb_id = 'zork', igdb_metadata = NULL, "
            "ss_metadata = NULL, ifdb_metadata = ? WHERE id = 2",
            (json.dumps({"genres": ["Cave crawl"]}),),
        )
        facets = conn.exec_driver_sql(
            "SELECT genres, ifdb_id FROM roms_facets WHERE rom_id IN (1, 2) "
            "ORDER BY rom_id"
        ).all()

    assert [tuple(row) for row in facets] == [
        ('["Strategy"]', None),
        ('["Cave crawl"]', "zork"),
    ]


def test_a_downgrade_and_a_second_upgrade_keep_every_row(old_library: sa.Engine):
    before_schema, before = _schema(old_library), _rows(old_library)

    _alembic("upgrade", "head")
    _alembic("downgrade", BASELINE_REVISION)
    downgraded = _schema(old_library)
    _assert_kept(before, _rows(old_library))

    _alembic("upgrade", "head")

    assert downgraded == before_schema
    _assert_kept(before, _rows(old_library))
    assert _is_sound(old_library)


def test_upgrading_at_head_changes_nothing(old_library: sa.Engine):
    _alembic("upgrade", "head")
    before = _schema(old_library), _rows(old_library)

    _alembic("upgrade", "head")

    assert (_schema(old_library), _rows(old_library)) == before


def test_altering_a_roms_column_keeps_the_rows_that_reference_it(
    old_library: sa.Engine,
):
    with old_library.begin() as conn:
        conn.exec_driver_sql("UPDATE roms SET revision = 'A'")
    schema, before = _schema(old_library), _rows(old_library)

    def change(op: Operations) -> None:
        with op.batch_alter_table("roms") as batch_op:
            batch_op.alter_column(
                "revision",
                existing_type=sa.String(100),
                type_=sa.String(200),
                nullable=False,
                server_default="1",
            )

    _migrate(old_library, change)

    _assert_kept(before, _rows(old_library))
    altered = _schema(old_library)
    roms = ("table", "roms")
    assert altered.pop(roms) != schema.pop(roms)
    assert altered == schema
    with old_library.connect() as conn:
        [column] = [
            c for c in sa.inspect(conn).get_columns("roms") if c["name"] == "revision"
        ]
    assert column["nullable"] is False
    assert isinstance(column["type"], sa.String)
    assert column["type"].length == 200


def test_a_batch_copy_of_a_parent_table_keeps_its_children(old_library: sa.Engine):
    before = _rows(old_library)

    def change(op: Operations) -> None:
        with op.batch_alter_table("platforms") as batch_op:
            batch_op.alter_column(
                "name", existing_type=sa.String(400), type_=sa.String(500)
            )
            batch_op.drop_column("url_logo")

    _migrate(old_library, change)

    _assert_kept(before, _rows(old_library))
    assert _is_sound(old_library)


def test_a_failed_migration_leaves_the_database_as_it_was(old_library: sa.Engine):
    before = _schema(old_library), _rows(old_library)

    def change(op: Operations) -> None:
        op.add_column("roms", sa.Column("new_id", sa.Integer()))
        op.execute("DELETE FROM rom_files")
        raise RuntimeError("stopped halfway")

    with pytest.raises(RuntimeError):
        _migrate(old_library, change)

    assert (_schema(old_library), _rows(old_library)) == before


def test_a_migration_that_breaks_references_is_rolled_back(old_library: sa.Engine):
    before = _rows(old_library)

    with pytest.raises(CommandError, match="broken references in"):
        _migrate(old_library, lambda op: op.execute("DELETE FROM roms WHERE id = 1"))

    assert _rows(old_library) == before


def test_a_rebuild_refuses_while_foreign_keys_would_cascade(old_library: sa.Engine):
    with old_library.connect() as conn, pytest.raises(UnsafeRebuildError):
        rebuild_table(conn, "roms", {})


def test_a_deleted_rows_id_is_not_reused_after_a_rebuild(old_library: sa.Engine):
    with old_library.begin() as conn:
        conn.exec_driver_sql("DELETE FROM roms WHERE id = 5")

    _alembic("upgrade", "head")

    with old_library.begin() as conn:
        _insert(
            conn,
            "roms",
            platform_id=1,
            name_sort_key="new",
            fs_name="New.zip",
            fs_name_no_tags="New",
            fs_name_no_ext="New",
            fs_extension="zip",
            fs_path="n64/roms",
            full_path_hash="x",
            fs_size_bytes=1,
        )
        assert conn.exec_driver_sql("SELECT max(id) FROM roms").scalar() == 6
