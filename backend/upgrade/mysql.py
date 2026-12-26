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
from upgrade.engine import MARKER_TABLE, Engine, Progress, Snapshot, ddl_hash
from upgrade.locks import lock_name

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
    {"binary", "varbinary", "tinyblob", "blob", "mediumblob", "longblob", "bit"}
    | {"geometry", "point", "linestring", "polygon", "multipoint"}
    | {"multilinestring", "multipolygon", "geometrycollection", "vector"}
)
_DEFINER = re.compile(r"\sDEFINER=(?:`(?:[^`]|``)*`|\S+?)@(?:`(?:[^`]|``)*`|\S+)")
_AUTO_INCREMENT = re.compile(r" AUTO_INCREMENT=\d+")


def quote(name: str) -> str:
    return "`" + name.replace("`", "``") + "`"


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
                values.append(self._text(value).replace("\n", "\\n"))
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
            triggers.append((self._text(name), self._text(row[1]), body))
        return triggers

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
            if len(encoded) + len(head) + 16 > packet:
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
            self._session(conn)
            present = dict(self._objects(conn))
            # Another app's table that is still there keeps what it wrote since.
            keep = {
                name
                for name, kind in present.items()
                if kind == "BASE TABLE" and not self.owns(name)
            }
            for name, kind in present.items():
                if kind == "VIEW":
                    self._run(conn, f"DROP VIEW IF EXISTS {quote(name)}")
            for name, kind in present.items():
                if kind == "BASE TABLE" and name not in keep:
                    self._run(conn, f"DROP TABLE IF EXISTS {quote(name)}")
            for name, _, _ in self._triggers(conn):
                if f"trigger {name}" in dumped.ddl:
                    self._run(conn, f"DROP TRIGGER IF EXISTS {quote(name)}")

            skipped = tuple(
                f"{verb} {quote(name)} ("
                for name in keep
                for verb in ("CREATE TABLE", "INSERT INTO")
            )
            for statement in read_statements(path, TERMINATORS):
                if skipped and statement.sql.startswith(skipped):
                    continue
                self._run(conn, statement.sql)
                if statement.sql.startswith("INSERT"):
                    self._run(conn, "COMMIT")
            self._run(conn, "COMMIT")

    # Locks

    def hold_lock(self) -> sa.Connection | None:
        conn = self.engine.connect()
        self.lift_limits(conn)
        name = _literal(lock_name("upgrade", self.engine.url.database))
        if self._rows(conn, f"SELECT GET_LOCK({name}, 0)")[0][0] == 1:
            return conn
        conn.close()
        return None

    def end_stray_migration(self) -> None:
        name = _literal(lock_name("migrate", self.engine.url.database))
        with self.engine.connect() as conn:
            for attempt in range(1200):
                owner = self._rows(conn, f"SELECT IS_USED_LOCK({name})")[0][0]
                if owner is None:
                    return
                if attempt == 0:
                    log.info("Stopping a migration that is still running on the server")
                    with suppress(Exception):
                        self._run(conn, f"KILL {int(owner)}")
                time.sleep(0.5)
        raise BackupError("A migration is still running on the database server")


def _literal(value: str) -> str:
    return "'" + value.replace("\\", "\\\\").replace("'", "''") + "'"
