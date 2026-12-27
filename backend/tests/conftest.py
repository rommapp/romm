import errno
import functools
import hashlib
import os
import re
import socket
import subprocess
import sys
import warnings
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Unpack
from unittest.mock import MagicMock

import alembic.config
import pytest
from alembic.script import ScriptDirectory
from hypothesis import settings
from joserfc import jwt
from sqlalchemy import (
    Connection,
    Engine,
    Select,
    Table,
    create_engine,
    event,
    exists,
    inspect,
    select,
    text,
)
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import sessionmaker
from tests.factories import (
    make_firmware,
    make_platform,
    make_rom,
    make_save,
    make_screenshot,
    make_state,
)

from adapters.services import response_validation
from config import ROMM_DB_DRIVER
from handler.auth.base_handler import auth_handler, oct_key
from handler.auth.constants import ALGORITHM
from handler.database import (
    db_memory_card_handler,
    db_permission_handler,
    db_rom_handler,
    db_user_handler,
)
from handler.database.base_handler import sync_engine
from handler.filesystem import fs_asset_handler, fs_retroarch_sync_handler
from handler.metadata.launchbox_handler.types import LAUNCHBOX_METADATA_STORE
from logger.formatter import SENSITIVE_KEYS
from models import load_all_models
from models.assets import MemoryCard, MemoryCardVersion
from models.base import BaseModel
from models.permission import PermissionGroup, PermissionGroupGrant, SystemGroupKey
from models.platform import Platform
from models.rom import Rom, RomFile
from models.user import Role, User
from tasks.scheduled.update_switch_titledb import SWITCH_TITLEDB_STORE
from utils import alembic_mysql  # noqa: F401  registers the MySQL Server DDL
from utils.database import get_db_url, is_sqlite

engine = create_engine(get_db_url(), pool_pre_ping=True)
session = sessionmaker(bind=engine, expire_on_commit=False)

settings.register_profile("ci", max_examples=200, deadline=None)
settings.register_profile("dev", max_examples=50, deadline=None)
settings.load_profile(os.getenv("HYPOTHESIS_PROFILE", "dev"))

# The test suite talks to nothing but the database; a connection anywhere else
# means a mock was missed. A workstation answers those instantly, a CI runner
# silently drops the packets and the test burns its whole socket timeout (up to
# two minutes for a broker transfer), so refuse them outright.
_ALLOWED_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
_real_connect = socket.socket.connect
_real_connect_ex = socket.socket.connect_ex


def _blocked(address: Any) -> bool:
    # Non-tuple addresses are unix sockets, which never leave the machine.
    return isinstance(address, tuple) and address[0] not in _ALLOWED_HOSTS


def _guarded_connect(sock: socket.socket, address: Any) -> None:
    if _blocked(address):
        raise OSError(
            errno.ENETUNREACH, f"outbound network blocked in tests: {address}"
        )
    _real_connect(sock, address)


def _guarded_connect_ex(sock: socket.socket, address: Any) -> int:
    if _blocked(address):
        return errno.ENETUNREACH
    return _real_connect_ex(sock, address)


socket.socket.connect = _guarded_connect  # type: ignore[method-assign,assignment]
socket.socket.connect_ex = _guarded_connect_ex  # type: ignore[method-assign,assignment]


def _delete_sqlite_files(database: str) -> None:
    for suffix in ("", "-wal", "-shm"):
        Path(f"{database}{suffix}").unlink(missing_ok=True)


def _ensure_database_exists() -> None:
    """Create the (possibly per-xdist-worker) test database if it's missing.

    The base `romm_test` database is provisioned by CI / local setup, but the
    per-worker databases used under pytest-xdist (`romm_test_gw0`, ...) are
    created on demand here, just before migrations run.
    """
    url = get_db_url()
    db_name = url.database
    if not db_name:
        return
    if ROMM_DB_DRIVER == "sqlite":
        _delete_sqlite_files(db_name)
        return

    # The name is interpolated into a CREATE DATABASE statement below;
    # identifiers can't be passed as bind parameters, so validate it up-front
    # rather than rely on quoting. Test databases are always plain identifiers
    # (`romm_test`, `romm_test_gw0`, ...).
    if not re.fullmatch(r"[A-Za-z0-9_]+", db_name):
        raise ValueError(f"Refusing to create database with unsafe name: {db_name!r}")

    if ROMM_DB_DRIVER in ("mariadb", "mysql"):
        # Connect to a maintenance schema that always exists; CREATE DATABASE is
        # a server-level command regardless of the connected schema.
        admin_engine = create_engine(url.set(database="information_schema"))
        with admin_engine.begin() as conn:
            conn.execute(text(f"CREATE DATABASE IF NOT EXISTS `{db_name}`"))
        admin_engine.dispose()
    elif ROMM_DB_DRIVER == "postgresql":
        # CREATE DATABASE can't run inside a transaction.
        admin_engine = create_engine(
            url.set(database="postgres"), isolation_level="AUTOCOMMIT"
        )
        with admin_engine.connect() as conn:
            found = conn.execute(
                text("SELECT 1 FROM pg_database WHERE datname = :name"),
                {"name": db_name},
            ).scalar()
            if not found:
                conn.execute(text(f'CREATE DATABASE "{db_name}"'))
        admin_engine.dispose()


def _drop_database() -> None:
    """Drop the temporary database a ROMM_TEST_DB_TAG run created."""
    url = get_db_url()
    db_name = url.database
    if ROMM_DB_DRIVER == "sqlite":
        engine.dispose()
        sync_engine.dispose()
        assert db_name
        _delete_sqlite_files(db_name)
        return
    if not db_name or not re.fullmatch(r"[A-Za-z0-9_]+", db_name):
        return

    engine.dispose()
    sync_engine.dispose()
    if ROMM_DB_DRIVER in ("mariadb", "mysql"):
        admin_engine = create_engine(url.set(database="information_schema"))
        with admin_engine.begin() as conn:
            conn.execute(text(f"DROP DATABASE IF EXISTS `{db_name}`"))
    elif ROMM_DB_DRIVER == "postgresql":
        admin_engine = create_engine(
            url.set(database="postgres"), isolation_level="AUTOCOMMIT"
        )
        with admin_engine.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)'))
    else:
        return
    admin_engine.dispose()


@pytest.fixture(autouse=True)
def raise_on_response_mismatch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(response_validation, "RAISE_ON_MISMATCH", True)


@pytest.fixture(autouse=True)
def metadata_dump_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Point the metadata dump stores at an empty folder of the test's own."""
    directory = tmp_path / "metadata"
    for store in (LAUNCHBOX_METADATA_STORE, SWITCH_TITLEDB_STORE):
        monkeypatch.setattr(store, "directory", directory)
    return directory


@pytest.fixture(autouse=True)
def assets_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Point the asset stores at a folder of the test's own."""
    # xdist workers' databases reuse ids, so each test needs its own asset root.
    directory = (tmp_path / "assets").resolve()
    for handler in (fs_asset_handler, fs_retroarch_sync_handler):
        monkeypatch.setattr(handler, "base_path", directory)
    return directory


@pytest.fixture
def lenient(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """Production mode: mismatches log to the returned mock instead of raising."""
    log = MagicMock()
    monkeypatch.setattr(response_validation, "RAISE_ON_MISMATCH", False)
    monkeypatch.setattr(response_validation, "_reported", set())
    monkeypatch.setattr(response_validation, "log", log)
    return log


_DEFINER_RE = re.compile(r"\s+DEFINER=\S+")


def _schema_names(conn: Connection, query: str, schema: str) -> Sequence[str]:
    """The first column of `query`, run with `schema` bound to `:s`."""
    return conn.execute(text(query), {"s": schema}).scalars().all()


def _copy_schema(conn: Connection, source: str, target: str) -> None:
    """Copy every table, row, view and trigger of `source` into `target`."""
    objects = conn.execute(
        text(
            "SELECT TABLE_NAME, TABLE_TYPE FROM information_schema.TABLES"
            " WHERE TABLE_SCHEMA = :s"
        ),
        {"s": source},
    ).all()
    tables = [name for name, kind in objects if kind == "BASE TABLE"]
    views = [name for name, kind in objects if kind == "VIEW"]
    triggers = _schema_names(
        conn,
        "SELECT TRIGGER_NAME FROM information_schema.TRIGGERS"
        " WHERE TRIGGER_SCHEMA = :s ORDER BY EVENT_OBJECT_TABLE, ACTION_ORDER",
        source,
    )
    columns: dict[str, list[str]] = {}
    for table, column in conn.execute(
        text(
            "SELECT TABLE_NAME, COLUMN_NAME FROM information_schema.COLUMNS"
            " WHERE TABLE_SCHEMA = :s AND COALESCE(GENERATION_EXPRESSION, '') = ''"
            " ORDER BY ORDINAL_POSITION"
        ),
        {"s": source},
    ):
        columns.setdefault(table, []).append(f"`{column}`")

    # Read the DDL from inside `source`, so views print unqualified table names.
    conn.exec_driver_sql(f"USE `{source}`")
    table_ddl = {
        t: conn.exec_driver_sql(f"SHOW CREATE TABLE `{t}`").one()[1] for t in tables
    }
    view_ddl = [
        _DEFINER_RE.sub(
            "", conn.exec_driver_sql(f"SHOW CREATE VIEW `{v}`").one()[1], count=1
        )
        for v in views
    ]
    trigger_ddl = [
        _DEFINER_RE.sub(
            "", conn.exec_driver_sql(f"SHOW CREATE TRIGGER `{t}`").one()[2], count=1
        )
        for t in triggers
    ]
    conn.exec_driver_sql(f"USE `{target}`")

    def run_ddl(ddl: str) -> None:
        # PyMySQL %-formats any statement it gets parameters for, even empty ones.
        conn.exec_driver_sql(ddl, execution_options={"no_parameters": True})

    def copy_table(table: str, ddl: str) -> None:
        run_ddl(ddl)
        cols = ", ".join(columns[table])
        conn.exec_driver_sql(
            f"INSERT INTO `{table}` ({cols}) SELECT {cols} FROM `{source}`.`{table}`"
        )

    # The version row goes in last, so a copy cut short reads as unmigrated.
    version_ddl = table_ddl.pop("alembic_version")
    conn.exec_driver_sql("SET FOREIGN_KEY_CHECKS = 0")
    for table, ddl in table_ddl.items():
        copy_table(table, ddl)
    conn.exec_driver_sql("SET FOREIGN_KEY_CHECKS = 1")
    # A view can select from another view, so retry until each finds its sources.
    pending = view_ddl
    while pending:
        failed = []
        for ddl in pending:
            try:
                run_ddl(ddl)
            except DBAPIError:
                failed.append(ddl)
        if len(failed) == len(pending):
            run_ddl(failed[0])
        pending = failed
    for ddl in trigger_ddl:
        run_ddl(ddl)
    copy_table("alembic_version", version_ddl)
    conn.commit()


def _alembic_version(conn: Connection, schema: str) -> str | None:
    if not inspect(conn).has_table("alembic_version", schema=schema):
        return None
    return conn.exec_driver_sql(
        f"SELECT version_num FROM `{schema}`.alembic_version"
    ).scalar()


def _recreate_database(conn: Connection, name: str) -> None:
    conn.exec_driver_sql(f"DROP DATABASE IF EXISTS `{name}`")
    conn.exec_driver_sql(f"CREATE DATABASE `{name}`")


def _migrations_digest() -> str:
    """Hash the migrations and the models and utils they import, so an edit rebuilds the template."""
    digest = hashlib.sha256()
    for path in sorted(
        path
        for root in ("alembic", "models", "utils")
        for path in Path(root).rglob("*.py")
    ):
        digest.update(str(path).encode() + b"\0" + path.read_bytes())
    return digest.hexdigest()[:12]


@contextmanager
def _server_lock(conn: Connection, name: str) -> Iterator[bool]:
    """Hold the MariaDB named lock `name`, yielding whether it was acquired."""
    lock = {"name": name}
    acquired = conn.execute(text("SELECT GET_LOCK(:name, 1800)"), lock).scalar() == 1
    try:
        yield acquired
    finally:
        if acquired:
            conn.execute(text("SELECT RELEASE_LOCK(:name)"), lock)


def _build_template(conn: Connection, prefix: str, template: str) -> None:
    """Migrate `template` from scratch, dropping every other `prefix` template first."""
    schemas: Sequence[str] = (
        conn.execute(text("SELECT SCHEMA_NAME FROM information_schema.SCHEMATA"))
        .scalars()
        .all()
    )
    for name in schemas:
        if name == prefix or name.startswith(f"{prefix}_"):
            conn.exec_driver_sql(f"DROP DATABASE `{name}`")
    _recreate_database(conn, template)
    # The app's engine binds DB_NAME at import, hence a subprocess.
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        env=os.environ | {"DB_NAME": template},
        check=True,
    )


@contextmanager
def _admin_connection() -> Iterator[Connection]:
    admin_engine = create_engine(get_db_url().set(database="information_schema"))
    try:
        with admin_engine.connect() as conn:
            yield conn
    finally:
        admin_engine.dispose()


@functools.cache
def _migrated_template() -> str | None:
    """Name a template database at the migration head, building it if needed."""
    # Shared by every checkout and ROMM_TEST_DB_TAG run, since the digest pins its schema.
    prefix = "romm_test_template"
    template = f"{prefix}_{_migrations_digest()}"
    head = ScriptDirectory.from_config(
        alembic.config.Config("alembic.ini")
    ).get_current_head()
    # The lock keeps concurrent sessions from building the same template at once.
    with _admin_connection() as conn, _server_lock(conn, prefix) as acquired:
        if not acquired:
            return None
        if _alembic_version(conn, template) != head:
            _build_template(conn, prefix, template)
    return template


_TEMPLATE_INPUT = "romm_db_template"


@pytest.hookimpl(optionalhook=True)
def pytest_configure_node(node: Any) -> None:
    """On the xdist controller, hand each unmigrated worker the template to clone."""
    url = get_db_url()
    if ROMM_DB_DRIVER not in ("mariadb", "mysql") or not url.database:
        return
    # The worker database name the rootdir conftest gives this worker.
    worker_db = f"{url.database}_{node.workerinput['workerid']}"
    with _admin_connection() as conn:
        if _alembic_version(conn, worker_db):
            return
    template = _migrated_template()
    if template:
        node.workerinput[_TEMPLATE_INPUT] = template


def _clone_template(template: str) -> None:
    """Replace this worker's database with a copy of `template`."""
    url = get_db_url()
    assert url.database
    worker_engine = create_engine(url)
    try:
        with worker_engine.connect() as conn:
            _recreate_database(conn, url.database)
            try:
                _copy_schema(conn, template, url.database)
            except DBAPIError as exc:
                warnings.warn(
                    f"Template clone failed, migrating from scratch: {exc}",
                    stacklevel=1,
                )
                # Leave alembic an empty database to migrate.
                _recreate_database(conn, url.database)
    finally:
        worker_engine.dispose()


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    # The slow migration tests go first so they overlap the rest of the suite.
    items.sort(key=lambda item: item.path.name != "test_migrations.py")


@pytest.fixture(scope="session", autouse=True)
def setup_database(request: pytest.FixtureRequest):
    _ensure_database_exists()
    template = getattr(request.config, "workerinput", {}).get(_TEMPLATE_INPUT)
    try:
        if template:
            _clone_template(template)
        alembic.config.main(argv=["upgrade", "head"])
        yield
    finally:
        if os.environ.get("ROMM_TEST_DB_TAG"):
            _drop_database()


# Rows the migrations seed, which tests expect to find.
_SEEDED_TABLES = frozenset(
    {PermissionGroup.__tablename__, PermissionGroupGrant.__tablename__}
)


@functools.cache
def _cleared_tables() -> tuple[tuple[Table, ...], Select[Unpack[tuple[Any, ...]]]]:
    """Every model table but views and seeded ones, children first, plus a row probe."""
    load_all_models()
    # Read once the database is migrated, as the views exist only then.
    skipped = _SEEDED_TABLES | set(inspect(engine).get_view_names())
    tables = tuple(
        table
        for table in reversed(BaseModel.metadata.sorted_tables)
        if table.name not in skipped
    )
    # One round trip finds the tables holding rows, so empty ones skip their DELETE.
    has_rows = select(*(exists().select_from(t).label(t.name) for t in tables))
    return tables, has_rows


def _clear_tables() -> None:
    tables, has_rows = _cleared_tables()
    with session.begin() as s:
        dirty = s.execute(has_rows).one()
        for table, has_any in zip(tables, dirty, strict=True):
            if has_any:
                s.execute(table.delete())


@pytest.fixture(autouse=True)
def clear_database():
    _clear_tables()
    # Drop any cached gallery filter values to keep tests isolated.
    db_rom_handler.invalidate_filter_values_cache()


@contextmanager
def _capture_statements(target: Engine) -> Iterator[list[str]]:
    """Every statement `target` runs inside the block."""
    statements: list[str] = []

    def before_execute(
        conn: object,
        cursor: object,
        statement: str,
        parameters: object,
        context: object,
        executemany: bool,
    ) -> None:
        statements.append(statement)

    event.listen(target, "before_cursor_execute", before_execute)
    try:
        yield statements
    finally:
        event.remove(target, "before_cursor_execute", before_execute)


@pytest.fixture
def executed_statements() -> Iterator[list[str]]:
    """Every statement the sync engine runs while the fixture is active."""
    with _capture_statements(sync_engine) as statements:
        yield statements


_VCR_REDACTED = "x" * 30

# The lookbehind stops RetroAchievements' `y` key matching inside `display=`.
_BODY_SECRET_RE = re.compile(
    rf"(?<![A-Za-z_-])({'|'.join(re.escape(k) for k in SENSITIVE_KEYS)})=[^&\s\"\\]*".encode(),
    re.IGNORECASE,
)


def _scrub_response_body(response: dict[str, Any]) -> dict[str, Any]:
    """Mask credentials that providers echo back inside response bodies."""
    body = response.get("body", {}).get("string")
    if isinstance(body, str):
        body = body.encode()
    if body:
        response["body"]["string"] = _BODY_SECRET_RE.sub(
            rf"\1={_VCR_REDACTED}".encode(), body
        )
    return response


@pytest.fixture(scope="module")
def vcr_config():
    """Fixture to configure VCR.py settings."""
    return {
        # Default `match_on`, plus raw_body.
        "match_on": ["method", "scheme", "host", "port", "path", "query", "raw_body"],
        "filter_headers": [(k, _VCR_REDACTED) for k in sorted(SENSITIVE_KEYS)],
        "filter_query_parameters": [(k, _VCR_REDACTED) for k in sorted(SENSITIVE_KEYS)],
        "before_record_response": _scrub_response_body,
    }


@pytest.fixture
def platform():
    return make_platform("test_platform_slug", name="test_platform")


@pytest.fixture
def other_platform():
    return make_platform("other_slug", name="other")


@pytest.fixture
def firmware(platform: Platform):
    """Firmware whose file is still on disk."""
    return make_firmware(platform, "present.bin")


@pytest.fixture
def missing_firmware(platform: Platform):
    """Firmware flagged by a scan as gone from the filesystem."""
    return make_firmware(platform, "gone.bin", missing=True)


@pytest.fixture
def rom(admin_user: User, platform: Platform):
    rom = make_rom(platform, "test_rom", slug="test_rom_slug")
    db_rom_handler.add_rom_user(rom_id=rom.id, user_id=admin_user.id)

    return rom


@pytest.fixture
def second_rom(admin_user: User, platform: Platform):
    """A second ROM on the same platform, for tests that scope by ROM."""
    rom = make_rom(platform, "test_rom_2", slug="test_rom_slug_2")
    db_rom_handler.add_rom_user(rom_id=rom.id, user_id=admin_user.id)

    return rom


@pytest.fixture
def rom_file(rom: Rom):
    """A single content file attached to the `rom` fixture."""
    rom_file = RomFile(
        rom_id=rom.id,
        file_name="test_rom.zip",
        file_path=rom.fs_path,
        file_size_bytes=1000,
    )
    return db_rom_handler.add_rom_file(rom_file)


@pytest.fixture
def multi_file_rom(admin_user: User, platform: Platform):
    """A ROM stored as a game folder with multiple files (e.g. multi-disc).

    Exercises the multi-file download path, where each entry's download name is
    derived from `file.rom.full_path` — the back-reference that must remain
    usable after the handler session closes.
    """
    rom = make_rom(
        platform,
        "test_multi_file_rom",
        fs_extension="",
        slug="test_multi_file_rom_slug",
    )
    db_rom_handler.add_rom_user(rom_id=rom.id, user_id=admin_user.id)

    folder_path = f"{rom.fs_path}/{rom.fs_name}"
    for file_name in ("disc1.bin", "disc2.bin"):
        db_rom_handler.add_rom_file(
            RomFile(
                rom_id=rom.id,
                file_name=file_name,
                file_path=folder_path,
                file_size_bytes=1,
            )
        )

    return db_rom_handler.get_rom(rom.id)


@pytest.fixture
def save(rom: Rom, platform: Platform, admin_user: User):
    """Slot-bound save (the canonical device-uploaded shape).

    Sync negotiation only considers saves with a non-null slot — null-slot
    saves are treated as web-UI / archival backups. Tests that need to
    represent an archival save should use the `archival_save` fixture.
    """
    return make_save(
        rom,
        admin_user,
        "test_save.sav",
        emulator="test_emulator",
        slot="autosave",
        file_path=f"{platform.slug}/saves/test_emulator",
        file_size_bytes=1.0,
    )


@pytest.fixture
def second_save(second_rom: Rom, platform: Platform, admin_user: User):
    """Slot-bound save on `second_rom`, to check ROM-scoped queries exclude it."""
    return make_save(
        second_rom,
        admin_user,
        "test_save_2.sav",
        emulator="test_emulator",
        slot="autosave",
        file_path=f"{platform.slug}/saves/test_emulator",
        file_size_bytes=1.0,
    )


@pytest.fixture
def archival_save(rom: Rom, platform: Platform, admin_user: User):
    """Null-slot save representing a web-UI / archival upload.

    These should never appear in negotiate plans.
    """
    return make_save(
        rom,
        admin_user,
        "archival.sav",
        emulator="test_emulator",
        slot=None,
        file_path=f"{platform.slug}/saves/test_emulator",
        file_size_bytes=1.0,
    )


@pytest.fixture
def state(rom: Rom, platform: Platform, admin_user: User):
    return make_state(
        rom,
        admin_user,
        "test_state.state",
        emulator="test_emulator",
        file_path=f"{platform.slug}/states/test_emulator",
        file_size_bytes=2.0,
    )


@pytest.fixture
def second_state(second_rom: Rom, platform: Platform, admin_user: User):
    """State on `second_rom`, to check ROM-scoped queries exclude it."""
    return make_state(
        second_rom,
        admin_user,
        "test_state_2.state",
        emulator="test_emulator",
        file_path=f"{platform.slug}/states/test_emulator",
        file_size_bytes=2.0,
    )


@pytest.fixture
def screenshot(rom: Rom, platform: Platform, admin_user: User):
    return make_screenshot(
        rom,
        admin_user,
        "test_screenshot.png",
        file_size_bytes=3.0,
    )


@pytest.fixture
def memory_card(admin_user: User, platform: Platform):
    """A private PCSX2 memory card owned by the admin user, no versions yet."""
    card = MemoryCard(
        user_id=admin_user.id,
        emulator="pcsx2",
        platform_id=platform.id,
        name="test_card",
        slot=1,
        is_public=False,
    )
    return db_memory_card_handler.add_card(card)


@pytest.fixture
def memory_card_version(memory_card: MemoryCard, platform: Platform):
    """A single snapshot attached to the `memory_card` fixture."""
    version = MemoryCardVersion(
        memory_card_id=memory_card.id,
        file_name="test_card.zip",
        file_name_no_tags="test_card",
        file_name_no_ext="test_card",
        file_extension="zip",
        file_path=f"{platform.slug}/memory_cards/pcsx2",
        file_size_bytes=4.0,
        content_hash="0123456789abcdef0123456789abcdef",
    )
    return db_memory_card_handler.add_version(version)


@functools.cache
def _password_hash(password: str) -> str:
    """Memoized: bcrypt costs a quarter-second and the user fixtures below hash
    the same three passwords for well over a thousand tests."""
    return auth_handler.get_password_hash(password)


@pytest.fixture
def admin_user():
    user = User(
        username="test_admin",
        hashed_password=_password_hash("test_admin_password"),
        role=Role.ADMIN,
    )
    return db_user_handler.add_user(user)


@pytest.fixture
def editor_user():
    # role collapses to `user`; editor-level access now comes from the group.
    group = db_permission_handler.get_system_group(SystemGroupKey.EDITOR)
    user = User(
        username="test_editor",
        hashed_password=_password_hash("test_editor_password"),
        role=Role.USER,
        permission_group_id=group.id if group else None,
    )
    return db_user_handler.add_user(user)


@pytest.fixture
def viewer_user():
    group = db_permission_handler.get_system_group(SystemGroupKey.VIEWER)
    user = User(
        username="test_viewer",
        hashed_password=_password_hash("test_viewer_password"),
        role=Role.USER,
        permission_group_id=group.id if group else None,
    )
    return db_user_handler.add_user(user)


@pytest.fixture
def expired_refresh_token(admin_user: User) -> str:
    expire = int((datetime.now(timezone.utc) + timedelta(seconds=-1)).timestamp())

    return jwt.encode(
        {"alg": ALGORITHM},
        {
            "sub": admin_user.username,
            "iss": "romm:oauth",
            "scopes": " ".join(admin_user.oauth_scopes),
            "type": "refresh",
            "jti": "expired-test-jti",
            "exp": expire,
        },
        oct_key,
    )


@pytest.fixture
def sqlite_without_foreign_keys() -> Iterator[None]:
    """Run on SQLite as `alembic/env.py` does, since a rebuild needs foreign keys off."""
    if not is_sqlite(sync_engine):
        yield
        return

    def disable(dbapi_connection: Any, *_args: Any) -> None:
        dbapi_connection.execute("PRAGMA foreign_keys = OFF")

    def enable(dbapi_connection: Any, *_args: Any) -> None:
        dbapi_connection.execute("PRAGMA foreign_keys = ON")

    event.listen(sync_engine, "checkout", disable)
    event.listen(sync_engine, "checkin", enable)
    yield
    event.remove(sync_engine, "checkout", disable)
    event.remove(sync_engine, "checkin", enable)
