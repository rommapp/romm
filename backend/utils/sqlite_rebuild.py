from collections.abc import Collection, Mapping

import sqlalchemy as sa

from utils.sqlite_dialect import begin_write, table_definitions

CONSTRAINT_WORDS = frozenset({"PRIMARY", "FOREIGN", "CONSTRAINT", "UNIQUE", "CHECK"})


class UnsafeRebuildError(RuntimeError):
    def __init__(self, table: str) -> None:
        super().__init__(
            f"Rebuilding {table} while foreign keys are enforced would delete every "
            "row that references it. Run PRAGMA foreign_keys = OFF before the "
            "transaction starts, as alembic/env.py does."
        )


class UnknownConstraintError(RuntimeError):
    def __init__(self, table: str, names: Collection[str]) -> None:
        super().__init__(
            f"{table} has no constraint named {', '.join(sorted(names))}. The SQLite "
            "baseline leaves most constraints unnamed, so this revision needs its own "
            "SQLite branch."
        )


def _quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _writable_columns(conn: sa.Connection, table: str) -> set[str]:
    rows = conn.exec_driver_sql(f"PRAGMA table_xinfo({_quoted(table)})")
    return {row.name for row in rows if not row.hidden}


def _indexes_over(conn: sa.Connection, table: str, columns: set[str]) -> set[str]:
    run = conn.exec_driver_sql
    return {
        index.name
        for index in run(f"PRAGMA index_list({_quoted(table)})")
        if columns
        & {part.name for part in run(f"PRAGMA index_info({_quoted(index.name)})")}
    }


def rebuild_table(
    conn: sa.Connection,
    table: str,
    changes: Mapping[str, str | None],
    *,
    add_constraints: Collection[str] = (),
    drop_constraints: Collection[str] = (),
) -> None:
    """Copy `table` into a new one, keeping its rows, constraints, indexes and triggers.

    An index over a dropped column goes with it, as on PostgreSQL.

    Args:
        changes: each changed column's new definition, or None to drop it.
        add_constraints: the definitions of new table constraints.
        drop_constraints: the names of table constraints to remove.
    """
    run = conn.exec_driver_sql
    if run("PRAGMA foreign_keys").scalar():
        raise UnsafeRebuildError(table)
    begin_write(conn.connection.driver_connection)

    dropped = {name for name, definition in changes.items() if definition is None}
    lost_indexes = _indexes_over(conn, table, dropped)
    saved = run(
        "SELECT type, name, sql FROM sqlite_master "
        "WHERE tbl_name = ? AND sql IS NOT NULL",
        (table,),
    ).all()
    [create] = [sql for kind, _, sql in saved if kind == "table"]
    parts = table_definitions(create)
    constraints = [part for part in parts if part.split()[0] in CONSTRAINT_WORDS]
    columns: dict[str, str | None] = {
        part.split()[0].strip('"'): part for part in parts if part not in constraints
    }
    named = {
        part.split()[1].strip('"'): part
        for part in constraints
        if part.startswith("CONSTRAINT")
    }
    if unknown := set(drop_constraints) - named.keys():
        raise UnknownConstraintError(table, unknown)
    kept = [
        part
        for part in constraints
        if part not in {named[name] for name in drop_constraints}
    ]
    definitions = [ddl for ddl in (columns | dict(changes)).values() if ddl]

    temporary = f"_rebuild_{table}"
    run(
        f"CREATE TABLE {temporary} "
        f"({', '.join([*definitions, *kept, *add_constraints])})"
    )
    names = ", ".join(
        _quoted(name)
        for name in sorted(
            _writable_columns(conn, table) & _writable_columns(conn, temporary)
        )
    )
    run(
        f"INSERT INTO {temporary} ({names}) "  # nosec B608
        f"SELECT {names} FROM {_quoted(table)}"
    )
    last_id = _last_id(conn, table)
    run(f"DROP TABLE {_quoted(table)}")
    run("PRAGMA legacy_alter_table = ON")
    run(f"ALTER TABLE {temporary} RENAME TO {_quoted(table)}")
    run("PRAGMA legacy_alter_table = OFF")
    if last_id is not None:
        run("DELETE FROM sqlite_sequence WHERE name = ?", (table,))
        run("INSERT INTO sqlite_sequence (name, seq) VALUES (?, ?)", (table, last_id))
    for kind, name, sql in saved:
        if kind != "table" and name not in lost_indexes:
            run(sql)
    run(f"ANALYZE {_quoted(table)}")


def _last_id(conn: sa.Connection, table: str) -> int | None:
    run = conn.exec_driver_sql
    if not run("SELECT 1 FROM sqlite_master WHERE name = 'sqlite_sequence'").scalar():
        return None
    return run("SELECT seq FROM sqlite_sequence WHERE name = ?", (table,)).scalar()
