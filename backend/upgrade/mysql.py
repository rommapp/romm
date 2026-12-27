"""Backup and restore for MariaDB and MySQL, whose table changes cannot be rolled back."""

import re
import time
from collections.abc import Iterator
from contextlib import suppress
from pathlib import Path
from typing import Any

import sqlalchemy as sa

from logger.logger import log
from upgrade.archive import ArchiveWriter, BackupError, TableDigest, read_statements
from upgrade.engine import (
    HALF_RESTORED,
    MARK_RESTORED,
    MARKER_TABLE,
    VERSION_TABLE,
    Engine,
    Progress,
    Snapshot,
    ddl_hash,
)
from upgrade.locks import lock_name, take_migration_lock

# Set for the dump, and written into the script so a restore reads it the same way.
SESSION = (
    "SET NAMES utf8mb4",
    "SET SESSION sql_mode='NO_AUTO_VALUE_ON_ZERO'",
    "SET SESSION time_zone='+00:00'",
    "SET SESSION foreign_key_checks=0",
    "SET SESSION unique_checks=0",
)
# Not every server knows each of these, so they are tried one by one.
LIMITS = (
    "SET SESSION max_statement_time=0",
    "SET SESSION max_execution_time=0",
    "SET SESSION net_write_timeout=3600",
    "SET SESSION net_read_timeout=3600",
    "SET SESSION wait_timeout=604800",
    "SET SESSION innodb_lock_wait_timeout=600",
)
TERMINATORS = (";;", ";")
INSERT_BYTES = 1024 * 1024
FLOAT_TYPES = frozenset({"float"})
BINARY_TYPES = frozenset(
    {"binary", "varbinary", "tinyblob", "blob", "mediumblob", "longblob"}
    | {"geometry", "point", "linestring", "polygon", "multipoint"}
    | {"multilinestring", "multipolygon", "geometrycollection", "vector"}
)
# What a restore makes and drops to see whether the server takes the backup.
TRIAL = "_alembic_tmp_romm_trial"
_CONSTRAINT = re.compile(r"(?<=\n  CONSTRAINT )`(?:[^`]|``)+`")
_VIEW = re.compile(r"CREATE [^`]*VIEW (`(?:[^`]|``)+`)")
_DEFINER = re.compile(r"\sDEFINER=(?:`(?:[^`]|``)*`|\S+?)@(?:`(?:[^`]|``)*`|\S+)")
_IDENTIFIER = r"(?:`(?:[^`]|``)+`|[\w$]+)"
_TRIGGER = re.compile(
    rf"(CREATE\s+TRIGGER\s+){_IDENTIFIER}(\s+\w+\s+\w+\s+ON\s+)({_IDENTIFIER})",
    re.IGNORECASE,
)
_QUOTED = re.compile(r"`(?:[^`]|``)+`")
_ESCAPED = re.compile(r"\\(.)", re.DOTALL)
_AUTO_INCREMENT = re.compile(r" AUTO_INCREMENT=\d+")


def quote(name: str) -> str:
    return "`" + name.replace("`", "``") + "`"


def _literal_for_any_driver(literal: str) -> str:
    r"""One line, with quotes doubled.

    MariaDB's driver looks for placeholders itself, and takes `\'` for a string's end.
    """
    return _quotes_doubled(literal).replace("\n", "\\n")


def _quotes_doubled(sql: str) -> str:
    return _ESCAPED.sub(lambda m: "''" if m[1] == "'" else m[0], sql)


class MySQLEngine(Engine):
    # Raw cursors throughout: SQLAlchemy hands drivers an empty parameter list,
    # and PyMySQL then reads every percent sign in the data as a placeholder.

    def _session(self, conn: sa.Connection) -> None:
        for sql in SESSION:
            self._run(conn, sql)
        self.lift_limits(conn)

    def lift_limits(self, conn: sa.Connection) -> None:
        for sql in LIMITS:
            with suppress(Exception):
                self._run(conn, sql)

    @staticmethod
    def _run(conn: sa.Connection, sql: str) -> None:
        cursor = conn.connection.cursor()
        try:
            cursor.execute(sql)
        finally:
            cursor.close()

    @staticmethod
    def _rows(conn: sa.Connection, sql: str) -> list[tuple[Any, ...]]:
        cursor = conn.connection.cursor()
        try:
            cursor.execute(sql)
            return [tuple(row) for row in cursor.fetchall()]
        finally:
            cursor.close()

    def _stream(self, conn: sa.Connection, sql: str) -> Iterator[tuple[Any, ...]]:
        dbapi: Any = conn.connection.dbapi_connection
        if conn.dialect.driver == "pymysql":
            from pymysql.cursors import SSCursor  # type: ignore[import-untyped]

            cursor = dbapi.cursor(SSCursor)
        else:
            cursor = dbapi.cursor(buffered=False)
        try:
            cursor.execute(sql)
            while rows := cursor.fetchmany(200):
                yield from rows
        finally:
            cursor.close()

    @staticmethod
    def _text(value: Any) -> str:
        return value.decode() if isinstance(value, (bytes, bytearray)) else str(value)

    def _objects(self, conn: sa.Connection) -> list[tuple[str, str]]:
        rows = self._rows(
            conn,
            "SELECT table_name, table_type FROM information_schema.tables "
            "WHERE table_schema = DATABASE() ORDER BY table_name",
        )
        return [
            (self._text(name), self._text(kind))
            for name, kind in rows
            if self._text(name) != MARKER_TABLE
        ]

    def size_bytes(self) -> int:
        size = self.scalar(
            "SELECT COALESCE(SUM(data_length), 0) FROM information_schema.tables "
            "WHERE table_schema = DATABASE()"
        )
        return int(size or 0)

    def _columns(self, conn: sa.Connection, table: str) -> list[tuple[str, str]]:
        """Each stored column's name and the expression that reads it as a literal."""
        rows = self._rows(
            conn,
            "SELECT column_name, data_type, extra FROM information_schema.columns "
            f"WHERE table_schema = DATABASE() AND table_name = {_literal(table)} "  # nosec B608
            "ORDER BY ordinal_position",
        )
        columns = []
        for name, kind, extra in rows:
            column, kind = quote(self._text(name)), self._text(kind).lower()
            if "GENERATED" in self._text(extra).upper().replace(
                "DEFAULT_GENERATED", ""
            ):
                continue
            if kind in BINARY_TYPES:
                literal = (
                    f"IF({column} IS NULL, 'NULL', CONCAT('x''', HEX({column}), ''''))"
                )
            elif kind == "bit":
                literal = f"IFNULL({column} + 0, 'NULL')"
            elif kind in FLOAT_TYPES:
                # A FLOAT prints six digits, and its DOUBLE value prints all of them.
                literal = f"QUOTE({column} + 0e0)"
            else:
                literal = f"QUOTE({column})"
            columns.append((column, literal))
        return columns

    def _literals(self, conn: sa.Connection, table: str) -> Iterator[str]:
        """Each row of `table` as the values list an INSERT takes."""
        columns = self._columns(conn, table)
        literals = ", ".join(literal for _, literal in columns)
        select = f"SELECT {literals} FROM {quote(table)}"  # nosec B608
        for row in self._stream(conn, select):
            values = []
            for (column, _), value in zip(columns, row, strict=True):
                # QUOTE answers a real NULL only for a value past max_allowed_packet.
                if value is None:
                    raise BackupError(
                        f"A value in {table}.{column} is larger than the server's "
                        "max_allowed_packet, so it cannot be backed up. Raise "
                        "max_allowed_packet on the database server and start again."
                    )
                values.append(_literal_for_any_driver(self._text(value)))
            yield ",".join(values)

    def _create_sql(self, conn: sa.Connection, name: str, kind: str) -> str:
        what = "VIEW" if kind == "VIEW" else "TABLE"
        row = self._rows(conn, f"SHOW CREATE {what} {quote(name)}")[0]
        sql = self._text(row[1])
        if what == "TABLE":
            return sql
        schema = self._text(self._rows(conn, "SELECT DATABASE()")[0][0])
        return _DEFINER.sub("", sql, count=1).replace(f"{quote(schema)}.", "")

    def _views_in_order(self, conn: sa.Connection, views: list[str]) -> list[str]:
        """Views with the ones they read first."""
        bodies = {name: self._create_sql(conn, name, "VIEW") for name in views}
        ordered: list[str] = []
        while bodies:
            ready = [
                name
                for name, body in bodies.items()
                if not any(quote(o) in body for o in bodies if o != name)
            ]
            for name in ready or list(bodies):
                ordered.append(name)
                del bodies[name]
        return ordered

    def _triggers(self, conn: sa.Connection) -> list[tuple[str, str, str]]:
        """Each trigger's name, sql_mode and body, in the order they fire."""
        rows = self._rows(
            conn,
            "SELECT trigger_name FROM information_schema.triggers "
            "WHERE trigger_schema = DATABASE() "
            "ORDER BY event_object_table, action_timing, event_manipulation, action_order",
        )
        triggers = []
        for (name,) in rows:
            row = self._rows(conn, f"SHOW CREATE TRIGGER {quote(self._text(name))}")[0]
            body = _DEFINER.sub("", self._text(row[2]), count=1)
            mode = self._text(row[1])
            if "NO_BACKSLASH_ESCAPES" not in mode:
                body = _quotes_doubled(body)
            triggers.append((self._text(name), mode, body))
        return triggers

    def _default_charset(self, conn: sa.Connection) -> str:
        """What sets the charset of new tables, which a migration may change."""
        [(charset, collation)] = self._rows(
            conn, "SELECT @@character_set_database, @@collation_database"
        )
        return (
            f"ALTER DATABASE CHARACTER SET {self._text(charset)} "
            f"COLLATE {self._text(collation)}"
        )

    def _start_snapshot(self, conn: sa.Connection) -> None:
        self._session(conn)
        self._run(conn, "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        self._run(conn, "START TRANSACTION WITH CONSISTENT SNAPSHOT")

    def dump(self, path: Path, progress: Progress | None = None) -> Snapshot:
        result = Snapshot()
        with self.engine.connect() as conn, ArchiveWriter(path) as out:
            self._start_snapshot(conn)
            packet = int(self._rows(conn, "SELECT @@max_allowed_packet")[0][0])
            limit = min(INSERT_BYTES, packet // 2)

            out.comment("RomM database backup (MariaDB/MySQL)")
            for sql in SESSION:
                out.statement(sql)

            default = result.ddl["database default"] = self._default_charset(conn)
            out.statement(default)
            objects = self._objects(conn)
            tables = [n for n, kind in objects if kind == "BASE TABLE"]
            views = [n for n, kind in objects if kind == "VIEW"]
            for name, kind in objects:
                if kind not in ("BASE TABLE", "VIEW"):
                    result.warnings.append(f"{name} ({kind}) is not backed up")

            for done, name in enumerate(tables):
                if progress:
                    progress(done, len(tables))
                create = self._create_sql(conn, name, "BASE TABLE")
                result.ddl[name] = ddl_hash(_AUTO_INCREMENT.sub("", create))
                out.comment(f"table {name}")
                out.statement(create)
                result.tables[name] = self._dump_rows(conn, out, name, limit, packet)

            out.client_line("DELIMITER ;;")
            for name, mode, body in self._triggers(conn):
                result.ddl[f"trigger {name}"] = ddl_hash(body)
                out.statement(f"SET SESSION sql_mode={_literal(mode)}", ";;")
                out.statement(body, ";;")
            out.statement(SESSION[1], ";;")
            out.client_line("DELIMITER ;")

            for name in self._views_in_order(conn, views):
                create = self._create_sql(conn, name, "VIEW")
                result.ddl[f"view {name}"] = ddl_hash(create)
                out.statement(create)
            conn.rollback()
        return result

    def _dump_rows(
        self,
        conn: sa.Connection,
        out: ArchiveWriter,
        table: str,
        limit: int,
        packet: int,
    ) -> TableDigest:
        digest = TableDigest()
        columns = ", ".join(column for column, _ in self._columns(conn, table))
        head = f"INSERT INTO {quote(table)} ({columns}) VALUES "  # nosec B608
        batch: list[str] = []
        size = 0
        for row in self._literals(conn, table):
            encoded = row.encode()
            digest.add(encoded)
            # With room for the words that proving it adds.
            if len(encoded) + len(head) + 64 > packet:
                raise BackupError(
                    f"A row in {table} is too large to write back with the server's "
                    "max_allowed_packet. Raise it on the database server and start again."
                )
            if batch and size + len(encoded) > limit:
                out.statement(head + ",".join(batch))
                batch, size = [], 0
            batch.append(f"({row})")
            size += len(encoded) + 3
        if batch:
            out.statement(head + ",".join(batch))
        return digest

    def snapshot(self, tables: frozenset[str] | None = None) -> Snapshot:
        result = Snapshot()
        with self.engine.connect() as conn:
            self._start_snapshot(conn)
            result.ddl["database default"] = self._default_charset(conn)
            for name, kind in self._objects(conn):
                if kind != "BASE TABLE" or (tables is not None and name not in tables):
                    continue
                create = self._create_sql(conn, name, kind)
                result.ddl[name] = ddl_hash(_AUTO_INCREMENT.sub("", create))
                digest = result.tables[name] = TableDigest()
                for row in self._literals(conn, name):
                    digest.add(row.encode())
            for name, _, body in self._triggers(conn):
                result.ddl[f"trigger {name}"] = ddl_hash(body)
            for name, kind in self._objects(conn):
                if kind == "VIEW":
                    create = self._create_sql(conn, name, kind)
                    result.ddl[f"view {name}"] = ddl_hash(create)
            conn.rollback()
        return result

    def restore(self, path: Path, dumped: Snapshot) -> None:
        with self.engine.connect() as conn:
            take_migration_lock(conn)
            self._session(conn)
            present = dict(self._objects(conn))
            # Another app's table or view that is still there stays as it is now.
            keep = {quote(name) for name in present if not self.owns(name)}
            self._prove(conn, path, keep)

            if VERSION_TABLE in present:
                self._run(conn, f"DELETE FROM {VERSION_TABLE}")  # nosec B608
                half = f"INSERT INTO {VERSION_TABLE} VALUES ('{HALF_RESTORED}')"  # nosec B608
                self._run(conn, half)
                self._run(conn, "COMMIT")
            for name, kind in present.items():
                if quote(name) not in keep and name != VERSION_TABLE:
                    what = "VIEW" if kind == "VIEW" else "TABLE"
                    self._run(conn, f"DROP {what} IF EXISTS {quote(name)}")
            for name, _, _ in self._triggers(conn):
                if f"trigger {name}" in dumped.ddl:
                    self._run(conn, f"DROP TRIGGER IF EXISTS {quote(name)}")

            # The revision goes back last, in one step with the marker.
            last = [f"DROP TABLE IF EXISTS {quote(VERSION_TABLE)}"]
            for sql in self._wanted(path, keep):
                if sql.startswith(_table_starts(quote(VERSION_TABLE))):
                    last.append(sql)
                    continue
                self._run(conn, sql)
                if sql.startswith("INSERT"):
                    self._run(conn, "COMMIT")
            for sql in last:
                self._run(conn, sql)
            if sa.inspect(conn).has_table(MARKER_TABLE):
                self._run(conn, MARK_RESTORED)
            self._run(conn, "COMMIT")

    def _wanted(self, path: Path, keep: set[str]) -> Iterator[str]:
        """The script's statements, without those that make what is kept."""
        skipped = tuple(start for name in keep for start in _table_starts(name))
        for statement in read_statements(path, TERMINATORS):
            view = _VIEW.match(statement.sql)
            if statement.sql.startswith(skipped) or (view and view[1] in keep):
                continue
            yield statement.sql

    @staticmethod
    def _driver_error(conn: sa.Connection) -> type[Exception]:
        dbapi: Any = conn.dialect.dbapi
        error: type[Exception] = dbapi.Error
        return error

    def _prove(self, conn: sa.Connection, path: Path, keep: set[str]) -> None:
        """Raise before anything is dropped if this server would refuse the script."""
        packet = int(self._rows(conn, "SELECT @@max_allowed_packet")[0][0])
        view_proven = False
        creates: dict[str, str] = {}
        try:
            for sql in self._wanted(path, keep):
                if len(sql.encode()) + 1 > packet:
                    raise BackupError(
                        "A statement in the backup is larger than the server's "
                        "max_allowed_packet. Raise it on the database server and "
                        "start again. Nothing was changed."
                    )
                if sql.startswith("CREATE TABLE "):
                    creates[_first_name(sql)] = sql
                    self._make_trial(conn, sql)
                elif sql.startswith("INSERT INTO "):
                    # The driver and the server read all of it, and nothing is written.
                    self._run(conn, f"EXPLAIN {_renamed(sql)}")
                elif trigger := _TRIGGER.match(sql):
                    table = quote(trigger[3].strip("`"))
                    if table in creates:
                        self._make_trial(conn, creates[table])
                    else:
                        self._run(conn, f"DROP TABLE IF EXISTS {TRIAL}")
                        self._run(conn, f"CREATE TABLE {TRIAL} LIKE {table}")
                    head = f"{trigger[1]}{TRIAL}{trigger[2]}{TRIAL}"
                    self._run(conn, head + sql[trigger.end() :])
                elif not view_proven and _VIEW.match(sql):
                    view_proven = True
                    self._run(conn, f"CREATE OR REPLACE VIEW {TRIAL}_view AS SELECT 1")
        except self._driver_error(conn) as exc:
            raise BackupError(
                f"This database server can't take the backup back: {exc}. Nothing was "
                "dropped. If its disk is full, free some space and start RomM again. "
                "Otherwise use the server the backup was made on, or a newer one."
            ) from exc
        finally:
            with suppress(Exception):
                self._run(conn, f"DROP VIEW IF EXISTS {TRIAL}_view")
                self._run(conn, f"DROP TABLE IF EXISTS {TRIAL}")

    def _make_trial(self, conn: sa.Connection, create: str) -> None:
        self._run(conn, f"DROP TABLE IF EXISTS {TRIAL}")
        body = _CONSTRAINT.sub(lambda m: f"{TRIAL}_{m.start()}", create)
        self._run(conn, _renamed(body))

    def prove(self, path: Path) -> None:
        with self.engine.connect() as conn:
            self._session(conn)
            self._prove(conn, path, set())

    # Locks

    def hold_lock(self) -> sa.Connection | None:
        conn = self.engine.connect()
        self.lift_limits(conn)
        name = _literal(lock_name("upgrade", self.engine.url.database))
        if self._rows(conn, f"SELECT GET_LOCK({name}, 0)")[0][0] == 1:
            return conn
        conn.close()
        return None

    def _migration_owner(self, conn: sa.Connection) -> int | None:
        name = _literal(lock_name("migrate", self.engine.url.database))
        owner = self._rows(conn, f"SELECT IS_USED_LOCK({name})")[0][0]
        return None if owner is None else int(owner)

    def migration_running(self) -> bool:
        with self.engine.connect() as conn:
            return self._migration_owner(conn) is not None

    def end_stray_migration(self) -> None:
        with self.engine.connect() as conn:
            for attempt in range(1200):
                owner = self._migration_owner(conn)
                if owner is None:
                    return
                if attempt == 0:
                    log.info("Stopping a migration that is still running on the server")
                    with suppress(Exception):
                        self._run(conn, f"KILL {owner}")
                time.sleep(0.5)
        raise BackupError("A migration is still running on the database server")


def _first_name(sql: str) -> str:
    found = _QUOTED.search(sql)
    assert found is not None
    return found[0]


def _renamed(sql: str) -> str:
    """The statement, about the trial table instead."""
    return _QUOTED.sub(TRIAL, sql, count=1)


def _table_starts(name: str) -> tuple[str, str]:
    """How the statements that make and fill a table begin, its name being quoted."""
    return f"CREATE TABLE {name} (", f"INSERT INTO {name} ("


def _literal(value: str) -> str:
    return "'" + value.replace("\\", "\\\\").replace("'", "''") + "'"
