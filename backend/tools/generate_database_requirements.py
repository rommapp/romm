#!/usr/bin/env python3
"""Print the database requirements table (Markdown) for the docs.

Run from the backend directory:

    uv run python -m tools.generate_database_requirements
"""

from utils.database import (
    DEFAULT_POSTGRESQL_MAJOR,
    MIN_MARIADB_VERSION,
    MIN_MYSQL_VERSION,
    MIN_POSTGRESQL_MAJOR,
    NEWEST_TESTED_POSTGRESQL_MAJOR,
)


def _dotted(version: tuple[int, ...]) -> str:
    return ".".join(map(str, version))


def requirements_table() -> str:
    """The supported databases and their versions, as a Markdown table."""
    rows = (
        ("Database", "`ROMM_DB_DRIVER`", "Supported versions", "Used for new installs"),
        ("---", "---", "---", "---"),
        (
            "PostgreSQL",
            "`postgresql`",
            f"{MIN_POSTGRESQL_MAJOR} or newer (tested up to {NEWEST_TESTED_POSTGRESQL_MAJOR})",
            f"Yes, version {DEFAULT_POSTGRESQL_MAJOR}",
        ),
        ("MariaDB", "`mariadb`", f"{_dotted(MIN_MARIADB_VERSION)} or newer", "No"),
        ("MySQL", "`mysql`", f"{_dotted(MIN_MYSQL_VERSION)} or newer", "No"),
    )
    return "\n".join(f"| {' | '.join(row)} |" for row in rows)


if __name__ == "__main__":
    print(requirements_table())
