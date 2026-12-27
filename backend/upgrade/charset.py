"""Brings the text of an old MySQL or MariaDB database to utf8mb4.

Servers once defaulted to latin1 or utf8mb3, which can't hold every game title, and
migrations write titles in full.
"""

import re
from collections import defaultdict
from collections.abc import Collection
from typing import Final

import sqlalchemy as sa

from logger.logger import log

WIDE: Final = "utf8mb4"
FALLBACK: Final = "utf8mb4_general_ci"


def _query(conn: sa.Connection, sql: str) -> list[tuple[str, ...]]:
    return [tuple(row) for row in conn.execute(sa.text(sql))]


class _Collations:
    def __init__(self, conn: sa.Connection) -> None:
        rows = conn.exec_driver_sql(f"SHOW COLLATION WHERE Charset = '{WIDE}'")
        self.known = {str(row[0]) for row in rows}

    def wide(self, collation: str) -> str:
        """The utf8mb4 collation that compares alike, so unique keys stay unique."""
        if collation.startswith(WIDE):
            return collation
        name = f"{WIDE}_{collation.partition('_')[2]}"
        return name if name in self.known else FALLBACK


def _definition(create: str, column: str, column_type: str, collation: str) -> str:
    """A column's line of SHOW CREATE TABLE, with another collation."""
    line = re.search(
        rf"^\s*(`{re.escape(column)}` {re.escape(column_type)})"
        r"(?: CHARACTER SET \w+)?(?: COLLATE \w+)?(.*?),?$",
        create,
        re.MULTILINE,
    )
    if line is None:
        raise ValueError(f"Can't read the definition of column {column}")
    return f"{line[1]} CHARACTER SET {WIDE} COLLATE {collation}{line[2]}"


def _text_keys(
    conn: sa.Connection, columns: Collection[tuple[str, str]]
) -> dict[str, dict[str, str]]:
    """The foreign keys touching `columns`: table to name to definition."""
    keys: dict[str, dict[str, str]] = defaultdict(dict)
    for table, name, column, other_table, other_column in _query(
        conn,
        "SELECT TABLE_NAME, CONSTRAINT_NAME, COLUMN_NAME, REFERENCED_TABLE_NAME, "
        "REFERENCED_COLUMN_NAME FROM information_schema.KEY_COLUMN_USAGE "
        "WHERE TABLE_SCHEMA = DATABASE() AND REFERENCED_TABLE_NAME IS NOT NULL",
    ):
        if (table, column) in columns or (other_table, other_column) in columns:
            create = _show_create(conn, table)
            line = re.search(
                rf"^\s*(CONSTRAINT `{re.escape(name)}` FOREIGN KEY .*?),?$",
                create,
                re.MULTILINE,
            )
            if line is None:
                raise ValueError(f"Can't read the definition of foreign key {name}")
            keys[table][name] = line[1]
    return keys


def _show_create(conn: sa.Connection, table: str) -> str:
    quoted = conn.dialect.identifier_preparer.quote(table)
    return str(conn.exec_driver_sql(f"SHOW CREATE TABLE {quoted}").one()[1])


def widen_text(conn: sa.Connection, tables: Collection[str]) -> None:
    """Convert every text column of `tables`, and the default for new ones."""
    if conn.dialect.name not in ("mysql", "mariadb"):
        return
    [(default,)] = _query(conn, "SELECT @@collation_database")
    collations = _Collations(conn)
    narrow = defaultdict(list)
    for table, column, column_type, collation in _query(
        conn,
        "SELECT TABLE_NAME, COLUMN_NAME, COLUMN_TYPE, COLLATION_NAME "
        "FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = DATABASE() "
        "AND COLLATION_NAME IS NOT NULL ORDER BY ORDINAL_POSITION",
    ):
        if not collation.startswith(WIDE):
            narrow[table].append((column, column_type, collation))
    outdated = [
        (table, collation)
        for table, collation in _query(
            conn,
            "SELECT TABLE_NAME, TABLE_COLLATION FROM information_schema.TABLES "
            "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_TYPE = 'BASE TABLE'",
        )
        if table in tables and (table in narrow or not collation.startswith(WIDE))
    ]

    quote = conn.dialect.identifier_preparer.quote
    if not default.startswith(WIDE):
        [(database,)] = _query(conn, "SELECT DATABASE()")
        conn.exec_driver_sql(
            f"ALTER DATABASE {quote(database)} CHARACTER SET {WIDE} "
            f"COLLATE {collations.wide(default)}"
        )
    if not outdated:
        return
    log.info(f"Converting {len(outdated)} tables to {WIDE}")
    # MariaDB refuses to change a column while a foreign key uses it.
    changed = {(table, column) for table, _ in outdated for column, *_ in narrow[table]}
    text_keys = _text_keys(conn, changed)
    [(checks,)] = _query(conn, "SELECT @@foreign_key_checks")
    conn.exec_driver_sql("SET SESSION foreign_key_checks = 0")
    try:
        for table, keys in text_keys.items():
            drops = ", ".join(f"DROP FOREIGN KEY {quote(name)}" for name in keys)
            conn.exec_driver_sql(f"ALTER TABLE {quote(table)} {drops}")
        for table, table_collation in outdated:
            create = _show_create(conn, table)
            changes = [
                f"MODIFY {_definition(create, column, kind, collations.wide(collation))}"
                for column, kind, collation in narrow[table]
            ]
            changes += [
                f"DEFAULT CHARACTER SET {WIDE} "
                f"COLLATE {collations.wide(table_collation)}",
                # Older row formats can't index columns this wide.
                "ROW_FORMAT = DYNAMIC",
            ]
            statement = f"ALTER TABLE {quote(table)} {', '.join(changes)}"
            conn.exec_driver_sql(statement.replace("%", "%%"))
        for table, keys in text_keys.items():
            adds = ", ".join(f"ADD {definition}" for definition in keys.values())
            conn.exec_driver_sql(f"ALTER TABLE {quote(table)} {adds}")
    finally:
        conn.exec_driver_sql(f"SET SESSION foreign_key_checks = {int(checks)}")
