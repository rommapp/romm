import os
import subprocess
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    ("driver", "port", "expected"),
    [
        (None, None, "mariadb 3306"),
        ("mysql", None, "mysql 3306"),
        ("postgresql", None, "postgresql 5432"),
        ("postgresql", "6000", "postgresql 6000"),
    ],
)
def test_db_port_defaults_to_the_drivers_port(
    driver: str | None, port: str | None, expected: str
) -> None:
    """A fresh interpreter, since `config` reads the environment at import."""
    env = {
        k: v for k, v in os.environ.items() if k not in ("ROMM_DB_DRIVER", "DB_PORT")
    }
    # Importing `config` would otherwise fill the unset variables from a local .env.
    env["PYTHON_DOTENV_DISABLED"] = "1"
    if driver:
        env["ROMM_DB_DRIVER"] = driver
    if port:
        env["DB_PORT"] = port

    result = subprocess.run(  # nosec B603
        [
            sys.executable,
            "-c",
            "import config as c; print(c.ROMM_DB_DRIVER, c.DB_PORT)",
        ],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )

    assert result.stdout.strip().splitlines()[-1] == expected
