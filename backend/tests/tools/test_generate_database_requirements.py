import os
import subprocess
import sys
from pathlib import Path

import pytest
from tools import generate_database_requirements
from tools.generate_database_requirements import requirements_table

BACKEND_DIR = Path(__file__).resolve().parents[2]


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


def test_the_command_runs_without_the_apps_settings() -> None:
    # `config` refuses to load without the key, and would otherwise read it from a local .env.
    env = {k: v for k, v in os.environ.items() if k != "ROMM_AUTH_SECRET_KEY"}
    env["PYTHON_DOTENV_DISABLED"] = "1"

    result = subprocess.run(  # nosec B603
        [sys.executable, "-m", "tools.generate_database_requirements"],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )

    assert result.stdout.strip() == requirements_table()
