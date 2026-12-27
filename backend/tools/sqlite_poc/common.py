"""Environments for the SQLite, PostgreSQL and MariaDB sides of the comparison."""

import json
import os
import statistics
import subprocess  # nosec B404 - fixed commands, no shell
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Final

BACKEND: Final = Path(__file__).resolve().parents[2]
DOCS: Final = BACKEND.parent / "docs" / "sqlite-poc"
RESULTS: Final = Path(os.environ.get("POC_RESULTS", DOCS / "results"))
LIBRARY: Final = Path(os.environ["POC_LIBRARY"])
SQLITE_PATH: Final = LIBRARY / "romm.db"
REDIS_DB: Final = os.environ.get("POC_REDIS_DB", "13")
VALKEY_CONTAINER: Final = os.environ.get("POC_VALKEY_CONTAINER", "romm-valkey-dev")
ENGINES: Final = os.environ.get("POC_ENGINES", "postgres,mariadb,sqlite").split(",")


def _server(engine: str, driver: str, port: str, user: str) -> dict[str, str]:
    prefix = f"POC_{engine.upper()}"
    return {
        "ROMM_DB_DRIVER": driver,
        "DB_HOST": "127.0.0.1",
        "DB_PORT": os.environ.get(f"{prefix}_PORT", port),
        "DB_USER": os.environ.get(f"{prefix}_USER", user),
        "DB_PASSWD": os.environ.get(f"{prefix}_PASSWORD", ""),
        "DB_NAME": os.environ.get(f"{prefix}_DATABASE", "romm_poc"),
    }


POSTGRES: Final = _server("postgres", "postgresql", "5432", "postgres")
DATABASES: Final = {
    "postgres": POSTGRES,
    "mariadb": _server("mariadb", "mariadb", "3306", "root"),
    "sqlite": {"ROMM_DB_DRIVER": "sqlite", "DB_SQLITE_PATH": str(SQLITE_PATH)},
}


def container(engine: str) -> str:
    return os.environ.get(f"POC_{engine.upper()}_CONTAINER", f"romm-{engine}")


def environment(engine: str) -> dict[str, str]:
    base = LIBRARY / "romm_base"
    (base / "config").mkdir(parents=True, exist_ok=True)
    (base / "library" / "roms").mkdir(parents=True, exist_ok=True)
    return (
        dict(os.environ)
        | {
            "ROMM_BASE_PATH": str(base),
            "ROMM_AUTH_SECRET_KEY": "x" * 32,
            "PYTHON_DOTENV_DISABLED": "1",
            "LOGLEVEL": "ERROR",
            "REDIS_HOST": "127.0.0.1",
            "REDIS_DB": REDIS_DB,
            "PYTHONPATH": str(BACKEND),
        }
        | DATABASES[engine]
    )


def flush_cache() -> None:
    subprocess.run(  # nosec B603 B607
        ["docker", "exec", VALKEY_CONTAINER, "valkey-cli", "-n", REDIS_DB, "flushdb"],
        capture_output=True,
        check=True,
    )


def save(name: str, content: Any) -> None:
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / f"{name}.json").write_text(json.dumps(content, indent=1) + "\n")


def middle(values: Iterable[float]) -> float:
    return round(statistics.median(values), 1)
