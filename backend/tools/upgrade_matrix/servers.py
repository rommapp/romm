"""Throwaway database servers in Docker, kept in memory and tuned for speed over safety."""

import gzip
import os
import time
import zlib
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

import sqlalchemy as sa
from tools.upgrade_matrix.proc import CommandFailed, run

PREFIX = os.environ.get("UPGRADE_MATRIX_PREFIX", "fx-")
PASSWORD = "matrix"  # nosec B105
USER = "romm"
# The oldest supported line of each engine, so that a dump restores into newer ones.
FIXTURE_IMAGES = {
    "mariadb": "mariadb:10.11.19",
    "mysql": "mysql:8.0",
    "postgresql": "postgres:16-alpine",
}
MYSQL_FAMILY = ("mariadb", "mysql")
REDIS_IMAGE = "redis:7.4-alpine"
REDIS_NAME = f"{PREFIX}db-redis"
REDIS_PORT = 20000 + zlib.crc32(REDIS_NAME.encode()) % 10000
OWN_DATABASE = "`{{own database}}`."
DRIVERS = {
    "mariadb": "mysql+pymysql",
    "mysql": "mysql+pymysql",
    "postgresql": "postgresql+psycopg",
}


@dataclass(frozen=True)
class ServerSpec:
    engine: str
    image: str
    # Server-wide defaults, as an administrator would set them; None keeps the image's.
    charset: str | None = None
    collation: str | None = None
    # Leaves binary logging and its trigger restriction as the image ships them.
    stock_binlog: bool = False

    @property
    def name(self) -> str:
        parts = [self.image.replace(":", "-").replace("/", "-")]
        parts += [part for part in (self.charset, self.collation) if part]
        if self.stock_binlog:
            parts.append("binlog")
        return PREFIX + "db-" + "-".join(parts)

    @property
    def port(self) -> int:
        return 20000 + zlib.crc32(self.name.encode()) % 10000


class Server:
    """One running container, holding one database per matrix cell."""

    def __init__(self, spec: ServerSpec) -> None:
        self.spec = spec

    # -- lifecycle ---------------------------------------------------------

    def start(self) -> None:
        running = run(
            ["docker", "ps", "-q", "--filter", f"name=^{self.spec.name}$"]
        ).strip()
        if not running:
            # One that was killed took its tmpfs with it.
            self.stop()
            run(["docker", "run", "-d", *self._docker_args()])
        self._wait()
        self._create_user()

    def stop(self) -> None:
        run(["docker", "rm", "-f", "-v", self.spec.name])

    def _docker_args(self) -> list[str]:
        spec = self.spec
        base = ["--name", spec.name, "--network", "host", "--shm-size", "256m"]
        if spec.engine == "postgresql":
            return [
                *base,
                *("--tmpfs", "/pgdata:size=6g", "-e", "PGDATA=/pgdata/data"),
                *("-e", f"POSTGRES_PASSWORD={PASSWORD}", spec.image),
                *("-c", f"port={spec.port}", "-c", "fsync=off"),
                *("-c", "synchronous_commit=off", "-c", "full_page_writes=off"),
                *("-c", "max_locks_per_transaction=256"),
            ]
        variable = "MARIADB" if spec.engine == "mariadb" else "MYSQL"
        options = [
            f"--port={spec.port}",
            "--innodb-flush-log-at-trx-commit=0",
            "--innodb-doublewrite=OFF",
            "--innodb-buffer-pool-size=192M",
            "--max-allowed-packet=256M",
            "--performance-schema=OFF",
        ]
        if spec.engine == "mysql":
            options.append("--mysqlx=OFF")
        if not spec.stock_binlog:
            options += ["--skip-log-bin", "--log-bin-trust-function-creators=1"]
        if spec.charset:
            options.append(f"--character-set-server={spec.charset}")
        if spec.collation:
            options.append(f"--collation-server={spec.collation}")
        return [
            *base,
            *("--tmpfs", "/var/lib/mysql:size=6g"),
            *("-e", f"{variable}_ROOT_PASSWORD={PASSWORD}"),
            spec.image,
            *options,
        ]

    def _wait(self, seconds: int = 120) -> None:
        deadline = time.monotonic() + seconds
        # The image's first boot serves its init scripts on the socket only, so TCP means ready.
        while True:
            try:
                self.admin("SELECT 1")
                return
            except sa.exc.DBAPIError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(1)

    def _create_user(self) -> None:
        if self.spec.engine == "postgresql":
            exists = f"SELECT 1 FROM pg_roles WHERE rolname = '{USER}'"  # nosec B608
            if not self.admin(exists):
                self.admin(f"CREATE ROLE {USER} LOGIN PASSWORD '{PASSWORD}'")
            return
        self.admin(f"CREATE USER IF NOT EXISTS '{USER}'@'%' IDENTIFIED BY '{PASSWORD}'")
        # RomM's own database only, as the documented setup grants it.
        self.admin(f"GRANT ALL PRIVILEGES ON `um\\_%`.* TO '{USER}'@'%'")

    # -- databases ---------------------------------------------------------

    def url(self, database: str | None, admin: bool = False) -> str:
        spec = self.spec
        root = "postgres" if spec.engine == "postgresql" else "root"
        user = root if admin else USER
        default = "postgres" if spec.engine == "postgresql" else ""
        suffix = "" if spec.engine == "postgresql" else "?charset=utf8mb4"
        return (
            f"{DRIVERS[spec.engine]}://{user}:{quote(PASSWORD)}@127.0.0.1:{spec.port}"
            f"/{database or default}{suffix}"
        )

    def engine(self, database: str) -> sa.Engine:
        return sa.create_engine(self.url(database), poolclass=sa.NullPool)

    def admin(self, sql: str) -> list[tuple[object, ...]]:
        engine = sa.create_engine(
            self.url(None, admin=True),
            poolclass=sa.NullPool,
            isolation_level="AUTOCOMMIT",
        )
        with engine.connect() as conn:
            result = conn.exec_driver_sql(sql.replace("%", "%%"))
            return [tuple(row) for row in result] if result.returns_rows else []

    def create_database(
        self, name: str, charset: str | None = None, collation: str | None = None
    ) -> None:
        self.drop_database(name)
        if self.spec.engine == "postgresql":
            self.admin(f"CREATE DATABASE {name} OWNER {USER}")
            return
        options = f" CHARACTER SET {charset}" if charset else ""
        options += f" COLLATE {collation}" if collation else ""
        self.admin(f"CREATE DATABASE `{name}`{options}")

    def drop_database(self, name: str) -> None:
        force = " WITH (FORCE)" if self.spec.engine == "postgresql" else ""
        self.admin(f"DROP DATABASE IF EXISTS {name}{force}")

    def app_env(self, database: str) -> dict[str, str]:
        """The variables a RomM process needs to use `database`."""
        return {
            "ROMM_DB_DRIVER": self.spec.engine,
            "DB_HOST": "127.0.0.1",
            "DB_PORT": str(self.spec.port),
            "DB_USER": USER,
            "DB_PASSWD": PASSWORD,
            "DB_NAME": database,
            "ROMM_AUTH_SECRET_KEY": "0" * 64,
            "REDIS_HOST": "127.0.0.1",
            "REDIS_PORT": str(REDIS_PORT),
        }

    # -- dumps -------------------------------------------------------------

    def dump(self, database: str, target: Path) -> None:
        if self.spec.engine == "postgresql":
            command = ["pg_dump", "-U", "postgres", "-p", str(self.spec.port), database]
        else:
            tool = "mariadb-dump" if self.spec.engine == "mariadb" else "mysqldump"
            command = [
                *(tool, "-uroot", f"-p{PASSWORD}", "-h127.0.0.1"),
                *(f"-P{self.spec.port}", "--routines", "--triggers"),
                *("--single-transaction", "--hex-blob", database),
            ]
            if self.spec.engine == "mysql":
                command[-1:-1] = ["--no-tablespaces", "--set-gtid-purged=OFF"]
        output = run(["docker", "exec", self.spec.name, *command])
        # MariaDB spells the database's own name inside a view's WITH clause.
        output = output.replace(f"`{database}`.", OWN_DATABASE)
        # mtime=0 keeps the archive reproducible.
        target.write_bytes(gzip.compress(output.encode(), compresslevel=6, mtime=0))

    def restore(self, database: str, source: Path) -> None:
        sql = gzip.decompress(source.read_bytes())
        sql = sql.replace(OWN_DATABASE.encode(), f"`{database}`.".encode())
        if self.spec.engine == "postgresql":
            command = [
                "psql",
                "-q",
                "-U",
                "postgres",
                "-p",
                str(self.spec.port),
                database,
            ]
        else:
            tool = "mariadb" if self.spec.engine == "mariadb" else "mysql"
            command = [
                *(tool, "-uroot", f"-p{PASSWORD}", "-h127.0.0.1"),
                *(f"-P{self.spec.port}", "--default-character-set=utf8mb4", database),
            ]
        run(["docker", "exec", "-i", self.spec.name, *command], stdin=sql)


def start_redis() -> None:
    """Start the Redis that RomM's modules connect to while Alembic imports them."""
    if run(["docker", "ps", "-q", "--filter", f"name=^{REDIS_NAME}$"]).strip():
        return
    run(
        [
            *("docker", "run", "-d", "--name", REDIS_NAME, "--network", "host"),
            *(REDIS_IMAGE, "redis-server", "--port", str(REDIS_PORT), "--save", ""),
        ]
    )


def stop_all() -> None:
    names = run(["docker", "ps", "-q", "--filter", f"name=^{PREFIX}db-"]).split()
    for name in names:
        try:
            run(["docker", "rm", "-f", "-v", name])
        except CommandFailed as exc:
            print(exc)
