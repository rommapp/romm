"""Backup and restore for PostgreSQL, where a whole restore is one transaction."""

import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import sqlalchemy as sa

from logger.logger import log
from upgrade.archive import ArchiveWriter, BackupError, TableDigest, read_statements
from upgrade.engine import (
    MARK_RESTORED,
    MARKER_TABLE,
    Engine,
    Progress,
    Snapshot,
    ddl_hash,
)
from upgrade.locks import lock_key, take_migration_lock

SESSION = (
    "SET client_encoding = 'UTF8'",
    "SET timezone = 'UTC'",
    "SET datestyle = 'ISO, YMD'",
    "SET intervalstyle = 'postgres'",
    "SET extra_float_digits = 1",
    "SET bytea_output = 'hex'",
    "SET standard_conforming_strings = on",
    "SET check_function_bodies = off",
)
LIMITS = (
    "SET statement_timeout = 0",
    "SET idle_in_transaction_session_timeout = 0",
    "SET idle_session_timeout = 0",
    "SET transaction_timeout = 0",
)
TERMINATORS = (";",)

# Leaves out what an extension installed, which CREATE EXTENSION brings back.
_NOT_EXTENSION = (
    "NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = {oid} "
    "AND d.classid = '{catalog}'::regclass AND d.deptype = 'e')"
)
# Every function a migration makes is named like this.
_OWN_FUNCTIONS = r"romm\_%"
_HERE = "current_schema()::regnamespace"


def quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _among(names: list[str]) -> str:
    """`= ANY` over names, where an empty list matches nothing."""
    return f"= ANY (ARRAY[{', '.join(map(_literal, names))}]::text[])"


def _grants(acl: str, owner: str, kind: str, name: str) -> str:
    """An expression for the statements that give others their rights on an object."""
    return (
        f"ARRAY(SELECT format('GRANT %s ON {kind} %s TO %s%s', g.privilege_type, "  # nosec B608
        f"{name}, CASE g.grantee WHEN 0 THEN 'PUBLIC' "
        "ELSE quote_ident(pg_get_userbyid(g.grantee)) END, "
        "CASE WHEN g.is_grantable THEN ' WITH GRANT OPTION' ELSE '' END) "
        f"FROM aclexplode({acl}) g WHERE g.grantee <> {owner})"
    )


@dataclass
class _Other:
    what: str
    statements: list[str]
    # Whether RomM's database user may run those statements.
    allowed: bool


class PostgresEngine(Engine):
    # The schema may be shared, so only RomM's tables and what they use are touched.

    @staticmethod
    def _run(conn: sa.Connection, sql: str) -> None:
        # A raw cursor: an empty parameter list would make each % a placeholder.
        cursor: Any = conn.connection.cursor()
        with cursor:
            cursor.execute(sql)

    @staticmethod
    def _rows(conn: sa.Connection, sql: str) -> list[tuple[Any, ...]]:
        cursor: Any = conn.connection.cursor()
        with cursor:
            cursor.execute(sql)
            return [tuple(row) for row in cursor.fetchall()]

    def lift_limits(self, conn: sa.Connection) -> None:
        for sql in LIMITS:
            self._try(conn, sql)

    def _try(self, conn: sa.Connection, sql: str) -> bool:
        """Run a statement the server may refuse without losing the transaction."""
        try:
            self._run(conn, f"SAVEPOINT attempt; {sql}; RELEASE attempt")
        except Exception:
            self._run(conn, "ROLLBACK TO SAVEPOINT attempt")
            return False
        return True

    def _session(self, conn: sa.Connection) -> None:
        for sql in SESSION:
            self._run(conn, sql)
        self.lift_limits(conn)

    def size_bytes(self) -> int:
        size = self.scalar(
            "SELECT COALESCE(SUM(pg_table_size(oid)), 0) FROM pg_class "
            f"WHERE relkind = 'r' AND relnamespace = {_HERE}"  # nosec B608
        )
        return int(size or 0)

    def _tables(self, conn: sa.Connection) -> list[str]:
        rows = self._rows(
            conn,
            "SELECT relname FROM pg_class c WHERE relkind = 'r' "
            f"AND relnamespace = {_HERE} AND "  # nosec B608
            + _NOT_EXTENSION.format(oid="c.oid", catalog="pg_class")
            + " ORDER BY relname",
        )
        return [name for (name,) in rows if self.owns(name)]

    def _regclass(self, name: str) -> str:
        return f"{_literal(quote(name))}::regclass"

    def _types(self, conn: sa.Connection, tables: list[str]) -> list[tuple[str, str]]:
        """The enum types that columns of `tables` have."""
        rows = self._rows(
            conn,
            "SELECT t.typname, string_agg(quote_literal(e.enumlabel), ', ' "
            "ORDER BY e.enumsortorder) FROM pg_type t "
            "JOIN pg_enum e ON e.enumtypid = t.oid "
            f"WHERE t.typnamespace = {_HERE} AND EXISTS (SELECT 1 "  # nosec B608
            "FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid "
            f"WHERE c.relnamespace = {_HERE} AND c.relname {_among(tables)} "
            "AND NOT a.attisdropped AND a.atttypid IN (t.oid, t.typarray)) AND "
            + _NOT_EXTENSION.format(oid="t.oid", catalog="pg_type")
            + " GROUP BY t.typname ORDER BY t.typname",
        )
        return [(n, f"CREATE TYPE {quote(n)} AS ENUM ({labels})") for n, labels in rows]

    def _functions(
        self, conn: sa.Connection, tables: list[str]
    ) -> list[tuple[str, str, bool]]:
        """Each function's signature, how to make it, and whether it is RomM's own."""
        return [
            (signature, sql, own)
            for signature, sql, own in self._rows(
                conn,
                "SELECT quote_ident(p.proname) || '(' || "
                "pg_get_function_identity_arguments(p.oid) || ')', "
                f"pg_get_functiondef(p.oid), p.proname LIKE '{_OWN_FUNCTIONS}' "
                "OR EXISTS (SELECT 1 FROM pg_trigger g JOIN pg_class c "
                "ON c.oid = g.tgrelid WHERE g.tgfoid = p.oid "
                f"AND c.relnamespace = {_HERE} AND c.relname {_among(tables)}) "
                "FROM pg_proc p "
                f"WHERE p.prokind = 'f' AND p.pronamespace = {_HERE} AND "  # nosec B608
                + _NOT_EXTENSION.format(oid="p.oid", catalog="pg_proc")
                + " ORDER BY p.oid",
            )
        ]

    def _sequences(
        self, conn: sa.Connection, tables: list[str]
    ) -> list[dict[str, Any]]:
        """The sequences `tables` own or take defaults from."""
        rows = self._rows(
            conn,
            "SELECT c.relname, format_type(s.seqtypid, NULL), s.seqstart, s.seqincrement, "
            "s.seqmin, s.seqmax, s.seqcache, s.seqcycle, t.relname, a.attname, "
            "COALESCE(d.deptype = 'i', false) "
            "FROM pg_sequence s JOIN pg_class c ON c.oid = s.seqrelid "
            "LEFT JOIN pg_depend d ON d.objid = c.oid AND d.classid = 'pg_class'::regclass "
            "AND d.refclassid = 'pg_class'::regclass AND d.deptype IN ('a', 'i') "
            "LEFT JOIN pg_class t ON t.oid = d.refobjid "
            "LEFT JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = d.refobjsubid "
            f"WHERE c.relnamespace = {_HERE} AND (t.relname {_among(tables)} "  # nosec B608
            "OR EXISTS (SELECT 1 FROM pg_depend u JOIN pg_attrdef f ON f.oid = u.objid "
            "JOIN pg_class o ON o.oid = f.adrelid "
            "WHERE u.classid = 'pg_attrdef'::regclass AND u.refobjid = c.oid "
            f"AND o.relnamespace = {_HERE} AND o.relname {_among(tables)})) "
            "ORDER BY c.relname",
        )
        keys = "name type start increment min max cache cycle table column identity".split()
        sequences = [dict(zip(keys, row, strict=True)) for row in rows]
        for seq in sequences:
            seq["last"], seq["called"] = self._rows(
                conn,
                f"SELECT last_value, is_called FROM {quote(seq['name'])}",  # nosec B608
            )[0]
        return sequences

    def _create_table(self, conn: sa.Connection, table: str) -> tuple[str, list[str]]:
        """The CREATE TABLE statement and the columns a COPY has to carry."""
        rows = self._rows(
            conn,
            "SELECT a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull, "
            "a.attgenerated, a.attidentity, pg_get_expr(ad.adbin, ad.adrelid), "
            "CASE WHEN a.attcollation <> t.typcollation THEN "
            "(SELECT quote_ident(n.nspname) || '.' || quote_ident(co.collname) "
            "FROM pg_collation co JOIN pg_namespace n ON n.oid = co.collnamespace "
            "WHERE co.oid = a.attcollation) END "
            "FROM pg_attribute a JOIN pg_type t ON t.oid = a.atttypid "
            "LEFT JOIN pg_attrdef ad ON ad.adrelid = a.attrelid AND ad.adnum = a.attnum "
            f"WHERE a.attrelid = {self._regclass(table)} AND a.attnum > 0 "  # nosec B608
            "AND NOT a.attisdropped ORDER BY a.attnum",
        )
        parts, stored = [], []
        for name, kind, not_null, generated, identity, default, collation in rows:
            part = f"{quote(name)} {kind}"
            if collation:
                part += f" COLLATE {collation}"
            if generated:
                word = "STORED" if generated == "s" else "VIRTUAL"
                part += f" GENERATED ALWAYS AS ({default}) {word}"
            else:
                stored.append(quote(name))
                if identity:
                    always = "ALWAYS" if identity == "a" else "BY DEFAULT"
                    part += f" GENERATED {always} AS IDENTITY"
                elif default is not None:
                    part += f" DEFAULT {default}"
            if not_null:
                part += " NOT NULL"
            parts.append(part)
        return (
            f"CREATE TABLE {quote(table)} (\n  " + ",\n  ".join(parts) + "\n)",
            stored,
        )

    def _constraints(
        self, conn: sa.Connection, table: str
    ) -> list[tuple[str, str, bool]]:
        rows = self._rows(
            conn,
            "SELECT conname, pg_get_constraintdef(oid), contype = 'f' FROM pg_constraint "
            f"WHERE conrelid = {self._regclass(table)} "  # nosec B608
            "AND contype IN ('p', 'u', 'c', 'x', 'f') "
            "ORDER BY array_position(ARRAY['p','u','c','x','f']::\"char\"[], contype), conname",
        )
        return [
            (n, f"ALTER TABLE {quote(table)} ADD CONSTRAINT {quote(n)} {body}", foreign)
            for n, body, foreign in rows
        ]

    def _indexes(self, conn: sa.Connection, table: str) -> list[tuple[str, str]]:
        return [
            (name, sql)
            for name, sql in self._rows(
                conn,
                "SELECT c.relname, pg_get_indexdef(i.indexrelid) FROM pg_index i "
                "JOIN pg_class c ON c.oid = i.indexrelid "
                f"WHERE i.indrelid = {self._regclass(table)} AND NOT EXISTS "  # nosec B608
                "(SELECT 1 FROM pg_constraint k WHERE k.conindid = i.indexrelid "
                "AND k.contype IN ('p', 'u', 'x')) ORDER BY c.relname",
            )
        ]

    def _triggers(self, conn: sa.Connection, table: str) -> list[tuple[str, str]]:
        return [
            (name, sql)
            for name, sql in self._rows(
                conn,
                "SELECT tgname, pg_get_triggerdef(oid) FROM pg_trigger "
                f"WHERE tgrelid = {self._regclass(table)} "  # nosec B608
                "AND NOT tgisinternal ORDER BY tgname",
            )
        ]

    def _views(self, conn: sa.Connection) -> list[tuple[str, str, str]]:
        """Each view's name, kind and body, with the ones it reads first."""
        rows = self._rows(
            conn,
            "WITH RECURSIVE v AS (SELECT oid, relname, relkind FROM pg_class c "
            f"WHERE relkind IN ('v', 'm') AND relnamespace = {_HERE} AND "  # nosec B608
            + _NOT_EXTENSION.format(oid="c.oid", catalog="pg_class")
            + "), reads AS (SELECT DISTINCT r.ev_class AS oid, d.refobjid AS on_oid "
            "FROM pg_rewrite r JOIN pg_depend d ON d.objid = r.oid "
            "AND d.classid = 'pg_rewrite'::regclass AND d.refclassid = 'pg_class'::regclass "
            "WHERE d.refobjid <> r.ev_class AND r.ev_class IN (SELECT oid FROM v) "
            "AND d.refobjid IN (SELECT oid FROM v)), "
            "depth AS (SELECT oid, 0 AS level FROM v UNION "
            "SELECT reads.oid, depth.level + 1 FROM reads "
            "JOIN depth ON depth.oid = reads.on_oid) "
            "SELECT v.relname, v.relkind::text, pg_get_viewdef(v.oid) FROM v "
            "JOIN (SELECT oid, MAX(level) AS level FROM depth GROUP BY oid) d USING (oid) "
            "ORDER BY d.level, v.relname",
        )
        return [(name, kind, body.rstrip().rstrip(";")) for name, kind, body in rows]

    def _copy_out(
        self,
        conn: sa.Connection,
        table: str,
        columns: list[str],
        take: Callable[[bytes], object],
    ) -> None:
        """Hand over the table's rows, one COPY line each.

        Not a generator: one that is left halfway keeps the connection locked.
        """
        # COPY from a SELECT, since a table with generated columns refuses otherwise.
        select = f"SELECT {', '.join(columns)} FROM {quote(table)}"  # nosec B608
        cursor: Any = conn.connection.cursor()
        with cursor, cursor.copy(f"COPY ({select}) TO STDOUT") as copy:
            rest = b""
            for block in copy:
                lines = (rest + bytes(block)).split(b"\n")
                rest = lines.pop()
                for line in lines:
                    take(line + b"\n")

    def _start_snapshot(self, conn: sa.Connection) -> None:
        self._session(conn)
        self._run(conn, "COMMIT")
        self._run(conn, "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")

    def dump(self, path: Path, progress: Progress | None = None) -> Snapshot:
        with self._reader() as conn, ArchiveWriter(path) as out:
            return self._read_all(conn, out, None, progress)

    def snapshot(self, tables: frozenset[str] | None = None) -> Snapshot:
        with self._reader() as conn:
            return self._read_all(conn, None, tables, None)

    def _reader(self) -> sa.Connection:
        # AUTOCOMMIT at the driver leaves BEGIN and COMMIT to the statements here.
        return self.engine.connect().execution_options(isolation_level="AUTOCOMMIT")

    def _read_all(
        self,
        conn: sa.Connection,
        out: ArchiveWriter | None,
        only: frozenset[str] | None,
        progress: Progress | None,
    ) -> Snapshot:
        result = Snapshot()
        self._run(conn, "BEGIN")
        self._start_snapshot(conn)

        def emit(sql: str) -> None:
            if out:
                out.statement(sql)

        if out:
            out.comment("RomM database backup (PostgreSQL)")
        for sql in SESSION:
            emit(sql)
        for (name,) in self._rows(
            conn,
            "SELECT extname FROM pg_extension WHERE extname <> 'plpgsql' ORDER BY 1",
        ):
            result.ddl[f"extension {name}"] = ""
            emit(f"CREATE EXTENSION IF NOT EXISTS {quote(name)}")
        tables = [t for t in self._tables(conn) if only is None or t in only]
        for name, sql in self._types(conn, tables):
            result.ddl[f"type {name}"] = ddl_hash(sql)
            emit(sql)
        sequences = self._sequences(conn, tables)
        for seq in sequences:
            if seq["identity"]:
                continue
            emit(
                f"CREATE SEQUENCE {quote(seq['name'])} AS {seq['type']} "
                f"INCREMENT BY {seq['increment']} MINVALUE {seq['min']} "
                f"MAXVALUE {seq['max']} START WITH {seq['start']} CACHE {seq['cache']}"
                + (" CYCLE" if seq["cycle"] else "")
            )
        for signature, sql, own in self._functions(conn, tables):
            if own:
                result.ddl[f"function {signature}"] = ddl_hash(sql)
                emit(sql)

        for done, table in enumerate(tables):
            if progress:
                progress(done, len(tables))
            create, columns = self._create_table(conn, table)
            constraints = self._constraints(conn, table)
            indexes, triggers = self._indexes(conn, table), self._triggers(conn, table)
            everything = [create, *(sql for _, sql, _ in constraints)]
            everything += [sql for _, sql in (*indexes, *triggers)]
            result.ddl[table] = ddl_hash("\n".join(everything))
            emit(create)
            digest = result.tables[table] = TableDigest()

            if out is None:
                self._copy_out(conn, table, columns, digest.add)
                continue
            into = f"COPY {quote(table)} ({', '.join(columns)}) FROM stdin"
            with out.copy(into) as write:

                def take(
                    line: bytes,
                    write: Callable[[bytes], object] = write,
                    d: TableDigest = digest,
                ) -> None:
                    d.add(line)
                    write(line)

                self._copy_out(conn, table, columns, take)
        # Keys and indexes go on once every table is filled, foreign keys last.
        for foreign_pass in (False, True):
            for table in tables:
                for _, sql, foreign in self._constraints(conn, table):
                    if foreign == foreign_pass:
                        emit(sql)
        for table in tables:
            for _, sql in self._indexes(conn, table):
                emit(sql)
        for name, kind, body in self._views(conn):
            if not self.owns(name):
                continue
            what = "MATERIALIZED VIEW" if kind == "m" else "VIEW"
            sql = f"CREATE {what} {quote(name)} AS {body}"
            result.ddl[f"view {name}"] = ddl_hash(sql)
            emit(sql)
            if kind == "m":
                for _, index in self._indexes(conn, name):
                    emit(index)
        for table in tables:
            for _, sql in self._triggers(conn, table):
                emit(sql)
        for seq in sequences:
            name = seq["name"]
            if seq["table"] and not seq["identity"]:
                emit(
                    f"ALTER SEQUENCE {quote(name)} OWNED BY "
                    f"{quote(seq['table'])}.{quote(seq['column'])}"
                )
            target = _literal(quote(name))
            if seq["identity"]:
                target = (
                    f"pg_get_serial_sequence({_literal(quote(seq['table']))}, "
                    f"{_literal(seq['column'])})"
                )
            emit(
                f"SELECT setval({target}, {seq['last']}, {str(seq['called']).lower()})"
            )
        self._run(conn, "ROLLBACK")
        return result

    def restore(self, path: Path, dumped: Snapshot) -> None:
        with self._reader() as conn:
            take_migration_lock(conn)
            self._run(conn, "BEGIN")
            self._session(conn)
            tables = self._tables(conn)
            types = self._types(conn, tables)
            sequences = self._sequences(conn, tables)
            functions = self._functions(conn, tables)
            others = self._others_that_go(conn, tables)
            for name, kind, _ in reversed(self._views(conn)):
                if self.owns(name):
                    what = "MATERIALIZED VIEW" if kind == "m" else "VIEW"
                    self._run(conn, f"DROP {what} IF EXISTS {quote(name)} CASCADE")
            for table in tables:
                self._run(conn, f"DROP TABLE IF EXISTS {quote(table)} CASCADE")
            # Whatever another app uses as well refuses to go, and is not made twice.
            for signature, _, own in functions:
                if own:
                    self._try(conn, f"DROP FUNCTION IF EXISTS {signature}")
            for seq in sequences:
                self._try(conn, f"DROP SEQUENCE IF EXISTS {quote(seq['name'])}")
            for name, _ in types:
                self._try(conn, f"DROP TYPE IF EXISTS {quote(name)}")
            for (name,) in self._rows(conn, "SELECT extname FROM pg_extension"):
                if name != "plpgsql" and f"extension {name}" not in dumped.ddl:
                    self._try(conn, f"DROP EXTENSION {quote(name)}")
            left = tuple(
                f"CREATE {kind} {quote(name)} AS "
                for kind, name in self._rows(
                    conn,
                    "SELECT 'TYPE', typname FROM pg_type WHERE typtype = 'e' "  # nosec B608
                    f"AND typnamespace = {_HERE} UNION ALL SELECT 'SEQUENCE', relname "
                    f"FROM pg_class WHERE relkind = 'S' AND relnamespace = {_HERE}",
                )
            )

            for statement in read_statements(path, TERMINATORS):
                if statement.sql.startswith(left):
                    continue
                if statement.copy_lines is None:
                    self._run(conn, statement.sql)
                    continue
                cursor: Any = conn.connection.cursor()
                with cursor, cursor.copy(statement.sql) as copy:
                    for line in statement.copy_lines:
                        copy.write(line)
            for other in others:
                if not self._try(conn, "; ".join(other.statements)):
                    log.warning(
                        f"Could not make the {other.what} of another app again. This "
                        f"made it: {'; '.join(other.statements)}"
                    )
            if sa.inspect(conn).has_table(MARKER_TABLE):
                self._run(conn, MARK_RESTORED)
            self._run(conn, "COMMIT")

    def cannot_put_back(self) -> list[str]:
        with self._reader() as conn:
            others = self._others_that_go(conn, self._tables(conn))
            return [other.what for other in others if not other.allowed]

    def _others_that_go(self, conn: sa.Connection, tables: list[str]) -> list[_Other]:
        """What other apps built on RomM's tables, which goes when those are dropped."""
        ours = f"c.relnamespace = {_HERE} AND c.relname {_among(tables)}"
        found = []
        # First, as filling a materialized view takes its owner's rights on our tables.
        for name, grants in self._rows(
            conn,
            "SELECT c.oid::regclass::text, "
            + _grants("c.relacl", "c.relowner", "TABLE", "c.oid::regclass")
            + f" FROM pg_class c WHERE c.relnamespace = {_HERE} "  # nosec B608
            f"AND c.relname {_among(sorted(self.own_tables))} "
            "AND c.relkind IN ('r', 'v', 'm') AND c.relacl IS NOT NULL",
        ):
            found += [_Other(f"right on {name}", [sql], True) for sql in grants]
        rights = "pg_has_role(current_user, {owner}, 'MEMBER') AND {place}"
        in_schema = "has_schema_privilege(current_user, {schema}, 'CREATE')"
        for signature, sql, allowed, owner, grants in self._rows(
            conn,
            "SELECT DISTINCT p.oid::regprocedure::text, pg_get_functiondef(p.oid), "
            + rights.format(
                owner="p.proowner", place=in_schema.format(schema="p.pronamespace")
            )
            + ", quote_ident(pg_get_userbyid(p.proowner)), "
            + _grants("p.proacl", "p.proowner", "FUNCTION", "p.oid::regprocedure")
            + " FROM pg_proc p JOIN pg_depend d ON d.objid = p.oid "
            "AND d.classid = 'pg_proc'::regclass JOIN pg_type t ON d.refobjid "
            "IN (t.oid, t.typarray) AND d.refclassid = 'pg_type'::regclass "
            "JOIN pg_class c ON c.oid = t.typrelid "
            f"WHERE {ours} AND p.prokind = 'f' "  # nosec B608
            f"AND p.proname NOT LIKE '{_OWN_FUNCTIONS}'",
        ):
            owned = f"ALTER FUNCTION {signature} OWNER TO {owner}"
            found.append(
                _Other(f"function {signature}", [sql, owned, *grants], allowed)
            )
        for name, here, bare, kind, body, options, allowed, owner, grants in self._rows(
            conn,
            "WITH RECURSIVE reads AS (SELECT DISTINCT r.ev_class AS oid, "
            "d.refobjid AS on_oid FROM pg_rewrite r JOIN pg_depend d "
            "ON d.objid = r.oid AND d.classid = 'pg_rewrite'::regclass "
            "AND d.refclassid = 'pg_class'::regclass WHERE d.refobjid <> r.ev_class), "
            f"found AS (SELECT c.oid, 0 AS level FROM pg_class c WHERE {ours} "  # nosec B608
            "UNION SELECT reads.oid, level + 1 FROM reads "
            "JOIN found ON found.oid = reads.on_oid), "
            "deepest AS (SELECT oid, MAX(level) AS level FROM found GROUP BY oid) "
            f"SELECT c.oid::regclass::text, c.relnamespace = {_HERE}, c.relname, "
            "c.relkind::text, pg_get_viewdef(c.oid), "
            "COALESCE(array_to_string(c.reloptions, ', '), ''), "
            + rights.format(
                owner="c.relowner", place=in_schema.format(schema="c.relnamespace")
            )
            + ", quote_ident(pg_get_userbyid(c.relowner)), "
            + _grants("c.relacl", "c.relowner", "TABLE", "c.oid::regclass")
            + " FROM deepest JOIN pg_class c USING (oid) "
            "WHERE c.relkind IN ('v', 'm') ORDER BY level, 1",
        ):
            if here and self.owns(bare):
                continue
            what = "MATERIALIZED VIEW" if kind == "m" else "VIEW"
            with_options = f" WITH ({options})" if options else ""
            made = [
                f"CREATE {what} {name}{with_options} AS {body.rstrip().rstrip(';')}"
            ]
            made += [
                sql
                for (sql,) in self._rows(
                    conn,
                    "SELECT pg_get_indexdef(indexrelid) FROM pg_index "
                    f"WHERE indrelid = {_literal(name)}::regclass",  # nosec B608
                )
            ]
            made += [f"ALTER {what} {name} OWNER TO {owner}", *grants]
            found.append(_Other(f"view {name}", made, allowed))
        for name, table, body, allowed in self._rows(
            conn,
            "SELECT quote_ident(k.conname), k.conrelid::regclass::text, "
            "pg_get_constraintdef(k.oid), "
            "pg_has_role(current_user, o.relowner, 'MEMBER') "
            "FROM pg_constraint k JOIN pg_class c ON c.oid = k.confrelid "
            "JOIN pg_class o ON o.oid = k.conrelid "
            f"WHERE k.contype = 'f' AND {ours} AND k.conparentid = 0 "  # nosec B608
            f"AND NOT (o.relnamespace = {_HERE} AND o.relname {_among(tables)})",
        ):
            # Rows added since may point at ones the backup lacks, hence NOT VALID.
            valid = "" if body.endswith("NOT VALID") else " NOT VALID"
            sql = f"ALTER TABLE {table} ADD CONSTRAINT {name} {body}{valid}"
            found.append(_Other(f"foreign key {name} of {table}", [sql], allowed))
        return found

    # Locks

    def _migration_owners(self, conn: sa.Connection) -> list[int]:
        rows = self._rows(
            conn,
            "SELECT l.pid FROM pg_locks l WHERE l.locktype = 'advisory' "
            "AND l.granted AND l.classid = 0 AND l.database = "
            "(SELECT oid FROM pg_database WHERE datname = current_database()) "
            f"AND l.objid = {lock_key('migrate')}",  # nosec B608
        )
        return [pid for (pid,) in rows]

    def migration_running(self) -> bool:
        with self._reader() as conn:
            return bool(self._migration_owners(conn))

    def hold_lock(self) -> sa.Connection | None:
        conn = self._reader()
        with suppress(Exception):
            self._run(conn, "SET idle_session_timeout = 0")
        key = lock_key("upgrade")
        if self._rows(conn, f"SELECT pg_try_advisory_lock({key})")[0][0]:
            return conn
        conn.close()
        return None

    def end_stray_migration(self) -> None:
        with self._reader() as conn:
            for attempt in range(1200):
                owners = self._migration_owners(conn)
                if not owners:
                    return
                if attempt == 0:
                    log.info("Stopping a migration that is still running on the server")
                    for pid in owners:
                        self._run(conn, f"SELECT pg_terminate_backend({pid})")
                time.sleep(0.5)
        raise BackupError("A migration is still running on the database server")
