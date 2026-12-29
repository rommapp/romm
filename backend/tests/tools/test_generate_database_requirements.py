import pytest
from tools import generate_database_requirements
from tools.generate_database_requirements import requirements_table


def test_the_table_reads_every_version_from_the_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name, value in {
        "MIN_POSTGRESQL_MAJOR": 21,
        "NEWEST_TESTED_POSTGRESQL_MAJOR": 23,
        "DEFAULT_POSTGRESQL_MAJOR": 22,
        "MIN_MARIADB_VERSION": (12, 3),
        "MIN_MYSQL_VERSION": (9, 0, 1),
    }.items():
        monkeypatch.setattr(generate_database_requirements, name, value)

    assert requirements_table().splitlines() == [
        "| Database | `ROMM_DB_DRIVER` | Supported versions | Used for new installs |",
        "| --- | --- | --- | --- |",
        "| PostgreSQL | `postgresql` | 21 or newer (tested up to 23) | Yes, version 22 |",
        "| MariaDB | `mariadb` | 12.3 or newer | No |",
        "| MySQL | `mysql` | 9.0.1 or newer | No |",
    ]
