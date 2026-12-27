"""The database servers, scratch folders and before/after readings the cases use."""

import gzip
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess  # nosec B404
import sys
import tarfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import sqlalchemy as sa

BACKEND = Path(__file__).resolve().parents[2]
LAUNCH = Path(__file__).with_name("launch.py")
PREFIX = "fa-"
USER, PASSWORD, DATABASE = "romm", "faults", "romm_faults"
OWN_DATABASE = b"`{{own database}}`."
ENGINES = {
    "mariadb": ("mariadb:10.11.19", 21611, "mysql+pymysql"),
    "mysql": ("mysql:8.4.13", 21612, "mysql+pymysql"),
    "postgresql": ("postgres:16-alpine", 21613, "postgresql+psycopg"),
}
REDIS = ("redis:7.4-alpine", 21610)


def sh(*args: str, stdin: bytes | None = None, check: bool = True) -> str:
    done = subprocess.run(args, input=stdin, capture_output=True)  # nosec B603
    if check and done.returncode:
        raise RuntimeError(f"{args[:5]}: {done.stderr.decode()[-1500:]}")
    return done.stdout.decode(errors="replace")


def mount_disk(folder: Path, size: str) -> None:
    """Mount a disk of its own at `folder`, so that filling it hurts nothing else."""
    folder.mkdir(parents=True, exist_ok=True)
    if folder.is_mount():
        return
    image = folder.with_suffix(".img")
    if not image.exists():
        sh("truncate", "-s", size, str(image))
        sh("mkfs.ext4", "-q", "-m", "0", str(image))
    sh("mount", "-o", "loop,barrier=0", str(image), str(folder))


def start_redis() -> None:
    image, port = REDIS
    if not sh("docker", "ps", "-q", "--filter", f"name=^{PREFIX}redis$"):
        sh("docker", "rm", "-f", f"{PREFIX}redis", check=False)
        command = ["docker", "run", "-d", "--name", f"{PREFIX}redis"]
        sh(*command, "--network", "host", image, "redis-server", "--port", str(port))


@dataclass
class State:
    """Everything a user could lose: rows by table, the schema, and files by path."""

    rows: dict[str, list[dict[str, Any]]]
    schema: dict[str, str]
    files: dict[str, str]

    def problems(self, now: State, volatile: set[tuple[str, str]] = frozenset()) -> list[str]:  # type: ignore[assignment]
        found = []
        for table in sorted(self.rows.keys() | now.rows.keys()):
            mine, theirs = self.rows.get(table), now.rows.get(table)
            if mine is None or theirs is None:
                found.append(
                    f"table {table} {'appeared' if mine is None else 'is gone'}"
                )
            elif (a := _stable(table, mine, volatile)) != (
                b := _stable(table, theirs, volatile)
            ):
                odd = next((x for x in a if x not in b), next(iter(b), ""))
                found.append(f"rows of {table}: {len(a)} to {len(b)}, e.g. {odd[:150]}")
        for name in sorted(self.schema.keys() | now.schema.keys()):
            if self.schema.get(name) != now.schema.get(name):
                found.append(f"definition of {name}")
        for path in sorted(self.files.keys() | now.files.keys()):
            if self.files.get(path) != now.files.get(path):
                word = "changed" if path in self.files and path in now.files else ""
                word = word or ("is gone" if path in self.files else "appeared")
                found.append(f"file {path} {word}")
        return found


def version_key(tag: str) -> list[int]:
    return [int(part) for part in tag.split(".")]


def _stable(
    table: str, rows: list[dict[str, Any]], volatile: set[tuple[str, str]]
) -> list[str]:
    return sorted(
        repr({c: v for c, v in row.items() if (table, c) not in volatile})
        for row in rows
    )


def volatile_columns(one: State, two: State) -> set[tuple[str, str]]:
    """Columns two identical upgrades fill differently, such as the time of the run."""
    found = set()
    for table, rows in one.rows.items():
        for column in rows[0] if rows else ():
            values = [
                sorted(repr(row[column]) for row in side.rows.get(table, []))
                for side in (one, two)
            ]
            if values[0] != values[1]:
                found.add((table, column))
    return found


@dataclass
class Lab:
    """One engine's server and one RomM folder, reset for every case."""

    kind: str
    root: Path
    fixtures: Path
    env: dict[str, str] = field(default_factory=dict)
    log: str = ""

    def __post_init__(self) -> None:
        self.image, self.port, self.driver = ENGINES[self.kind]
        self.name = f"{PREFIX}{self.kind}"
        self.disk = self.root / f"{self.kind}-disk"
        self.small = self.root / f"{self.kind}-small"
        self.romm = self.root / f"{self.kind}-romm"
        self.mysql = self.kind != "postgresql"
        self.resets = 0

    # The server

    def start(self) -> None:
        mount_disk(self.disk, "1500m")
        mount_disk(self.small, "40m")
        if not sh("docker", "ps", "-aq", "--filter", f"name=^{self.name}$"):
            sh("docker", "run", "-d", *self._docker_args())
        elif not self.pid():
            sh("docker", "start", self.name)
        self.wait()
        if self.mysql:
            self.admin(
                f"CREATE USER IF NOT EXISTS '{USER}'@'%' IDENTIFIED BY '{PASSWORD}'"
            )
            self.admin(f"GRANT ALL PRIVILEGES ON `{DATABASE}`.* TO '{USER}'@'%'")
        elif (USER,) not in self.admin("SELECT rolname FROM pg_roles"):
            self.admin(f"CREATE ROLE {USER} LOGIN PASSWORD '{PASSWORD}'")

    def _docker_args(self) -> list[str]:
        base = ["--name", self.name, "--network", "host", "-v", f"{self.disk}:/data"]
        base += ["--memory", "400m", "--memory-swap", "400m"]
        if not self.mysql:
            settings = ("-e", "PGDATA=/data/db", "-e", f"POSTGRES_PASSWORD={PASSWORD}")
            # What a killed server loses is what counts here, not what a power cut would.
            options = ["-c", f"port={self.port}", "-c", "fsync=off"]
            return [*base, *settings, self.image, *options, "-c", "shared_buffers=48MB"]
        variable = "MARIADB" if self.kind == "mariadb" else "MYSQL"
        options = [f"--port={self.port}", "--datadir=/data/db", "--log-bin"]
        options += ["--server-id=1", "--log-bin-trust-function-creators=1"]
        options += ["--innodb-buffer-pool-size=64M", "--performance-schema=OFF"]
        options += ["--innodb-flush-log-at-trx-commit=2", "--sync-binlog=0"]
        options += ["--mysqlx=OFF"] if self.kind == "mysql" else []
        (self.disk / "db").mkdir(exist_ok=True)
        os.chown(self.disk / "db", 999, 999)
        return [
            *base,
            "-e",
            f"{variable}_ROOT_PASSWORD={PASSWORD}",
            self.image,
            *options,
        ]

    def pid(self) -> int:
        out = sh("docker", "inspect", "-f", "{{.State.Pid}}", self.name, check=False)
        return int(out.strip() or 0)

    def wait(self, seconds: int = 90) -> None:
        deadline = time.monotonic() + seconds
        while True:
            try:
                self.admin("SELECT 1")
                return
            except sa.exc.DBAPIError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.5)

    def revive(self, after: float = 1.0) -> None:
        """Bring the server back `after` seconds from the moment it is found dead."""
        while self.pid():
            time.sleep(0.2)
        time.sleep(after)
        sh("docker", "start", self.name)

    def url(self, admin: bool = False, database: str | None = DATABASE) -> str:
        user = ("root" if self.mysql else "postgres") if admin else USER
        suffix = "?charset=utf8mb4" if self.mysql else ""
        name = database or ("" if self.mysql else "postgres")
        return f"{self.driver}://{user}:{PASSWORD}@127.0.0.1:{self.port}/{name}{suffix}"

    def admin(self, sql: str, database: str | None = None) -> list[tuple[Any, ...]]:
        engine = sa.create_engine(
            self.url(True, database),
            poolclass=sa.NullPool,
            isolation_level="AUTOCOMMIT",
        )
        with engine.connect() as conn:
            result = conn.exec_driver_sql(sql.replace("%", "%%"))
            return [tuple(row) for row in result] if result.returns_rows else []

    # One case

    def source(self, release: str) -> Path:
        """`+latin1+latin1_swedish_ci/3.0.0` is a release on a variant of the engine."""
        variant, _, tag = release.rpartition("/")
        return self.fixtures / f"{self.kind}{variant}" / tag

    def every_release(self) -> list[str]:
        """Each release there is a fixture of, on every variant of the engine."""
        found = []
        for folder in sorted(self.fixtures.glob(f"{self.kind}*")):
            variant = folder.name.removeprefix(self.kind)
            tags = sorted(folder.iterdir(), key=lambda p: version_key(p.name))
            found += [f"{variant}/{tag.name}" if variant else tag.name for tag in tags]
        return found

    def reset(self, release: str) -> None:
        """Back to the fixture: the release's own database and files, and no backups."""
        source = self.source(release)
        self.unlock_backups()
        self.resets += 1
        if self.resets % 8 == 0:
            # It gathers memory with every table made, up to its limit.
            sh("docker", "restart", self.name)
        self.start()
        self.empty_balloons()
        if self.mysql:
            # A hundred cases would fill the disk with binary logs.
            is_mysql = self.kind == "mysql"
            self.admin("RESET BINARY LOGS AND GTIDS" if is_mysql else "RESET MASTER")
        for folder in (self.romm, self.small):
            folder.mkdir(exist_ok=True)
            self.empty(folder)
        with tarfile.open(source / "romm.tar.gz") as archive:
            archive.extractall(self.romm, filter="data")
        for name in ("assets", "resources", "config", "library"):
            (self.romm / name).mkdir(exist_ok=True)
        config = self.romm / "config" / "config.yml"
        if not config.exists():
            config.write_text("exclude:\n  platforms: []\n")
        sql = gzip.decompress((source / "dump.sql.gz").read_bytes())
        port = str(self.port)
        if self.mysql:
            sql = sql.replace(OWN_DATABASE, f"`{DATABASE}`.".encode())
            self.admin(f"DROP DATABASE IF EXISTS {DATABASE}")
            charset = "CHARACTER SET latin1" if "+latin1" in release else ""
            self.admin(f"CREATE DATABASE {DATABASE} {charset}")
            client = "mariadb" if self.kind == "mariadb" else "mysql"
            command = [client, "-uroot", f"-p{PASSWORD}", "-h127.0.0.1", f"-P{port}"]
            command += ["--default-character-set=utf8mb4", DATABASE]
        else:
            self.admin(f"DROP DATABASE IF EXISTS {DATABASE} WITH (FORCE)")
            self.admin(f"CREATE DATABASE {DATABASE} OWNER {USER}")
            command = ["psql", "-q", "-U", "postgres", "-p", port, DATABASE]
        sh("docker", "exec", "-i", self.name, *command, stdin=sql)
        if not self.mysql:
            self.admin(f"ALTER SCHEMA public OWNER TO {USER}", DATABASE)
        self.env = {
            "ROMM_BASE_PATH": str(self.romm),
            "ROMM_DB_DRIVER": self.kind,
            "DB_HOST": "127.0.0.1",
            "DB_PORT": port,
            "DB_USER": USER,
            "DB_PASSWD": PASSWORD,
            "DB_NAME": DATABASE,
            "ROMM_AUTH_SECRET_KEY": "0" * 64,
            "REDIS_HOST": "127.0.0.1",
            "REDIS_PORT": str(REDIS[1]),
        }
        self.log = ""

    @staticmethod
    def empty(folder: Path) -> None:
        for path in folder.iterdir():
            shutil.rmtree(path) if path.is_dir() else path.unlink()

    @property
    def backups(self) -> Path:
        return Path(self.env.get("ROMM_BACKUP_PATH") or self.romm / "backups")

    def lock_backups(self) -> None:
        folder = str(self.backups)
        sh("mount", "--bind", folder, folder)
        sh("mount", "-o", "remount,bind,ro", folder)

    def unlock_backups(self) -> None:
        sh("umount", str(self.romm / "backups"), check=False)
        self.restore_romm_folder()

    def restore_romm_folder(self) -> None:
        """Undo a case that put the RomM folder on a disk of its own."""
        while self.romm.is_mount():
            sh("umount", str(self.romm))

    def empty_balloons(self) -> None:
        for folder in (self.disk, self.small, self.romm):
            (folder / "balloon").unlink(missing_ok=True)

    def begin(self, mode: str = "good", **env: str) -> subprocess.Popen[bytes]:
        ambient = {k: v for k, v in os.environ.items() if not k.startswith("FAULT")}
        return subprocess.Popen(  # nosec B603
            [sys.executable, str(LAUNCH), "run"],
            cwd=BACKEND,
            env=ambient | self.env | {"FAULT_MODE": mode} | env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )

    def finish(self, process: subprocess.Popen[bytes], timeout: float = 400) -> int:
        """The exit code; 124 stands for a run that had to be stopped."""
        try:
            output, _ = process.communicate(timeout=timeout)
            code = process.returncode
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            output, _ = process.communicate()
            code = 124
        # A child that outlives the runner would not outlive a container.
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        text = re.sub(r"\x1b\[[0-9;]*m", "", output.decode(errors="replace"))
        self.log += f"===== exit {code}\n{text}"
        return code

    def run(
        self, mode: str = "good", fault: dict[str, Any] | None = None, **env: str
    ) -> int:
        fault = dict(fault or {})
        if fault:
            fault["pid"] = self.pid()
        process = self.begin(mode, FAULT=json.dumps(fault), **env)
        if fault.get("action") == "database":
            threading.Thread(target=self._revive_when_struck, args=(process,)).start()
        return self.finish(process)

    def _revive_when_struck(self, process: subprocess.Popen[bytes]) -> None:
        while process.poll() is None and self.pid():
            time.sleep(0.2)
        if not self.pid():
            self.revive(2)

    # Readings

    def read(self) -> State:
        """Again while the server still ends a statement of a killed migration."""
        for _ in range(20):
            try:
                return self._read()
            except sa.exc.OperationalError as exc:
                if "concurrent DDL" not in str(exc):
                    raise
                time.sleep(1)
        return self._read()

    def _read(self) -> State:
        engine = sa.create_engine(self.url(True), poolclass=sa.NullPool)
        with engine.connect() as conn:
            rows, schema = (self._mysql if self.mysql else self._postgres)(conn)
        files = {}
        for name in ("assets", "resources", "config", "library"):
            for path in (self.romm / name).rglob("*"):
                # Backups go there when their usual folder can't be written.
                if path.is_file() and ".backups" not in path.parts:
                    digest = hashlib.sha256(path.read_bytes()).hexdigest()
                    files[str(path.relative_to(self.romm))] = digest
        return State(rows, schema, files)

    def _mysql(self, conn: sa.Connection) -> tuple[dict[str, Any], dict[str, str]]:
        def ask(sql: str) -> list[dict[str, Any]]:
            return [dict(r) for r in conn.execute(sa.text(sql)).mappings()]

        rows, schema = {}, {}
        schema["the database"] = str(ask("SELECT @@collation_database AS c")[0]["c"])
        for record in ask("SHOW FULL TABLES"):
            name, kind = record.values()
            made = [*conn.execute(sa.text(f"SHOW CREATE TABLE `{name}`")).one()][1]
            made = re.sub(r" AUTO_INCREMENT=\d+| DEFINER=\S+", "", made)
            schema[name] = made
            if kind == "BASE TABLE":
                columns = [
                    (
                        f"`{c['Field']}` + 0e0 AS `{c['Field']}`"
                        if c["Type"] == "float"
                        else f"`{c['Field']}`"
                    )
                    for c in ask(f"SHOW COLUMNS FROM `{name}`")  # nosec B608
                ]
                sql = f"SELECT {', '.join(columns)} FROM `{name}`"  # nosec B608
                rows[name] = ask(sql)
        for record in ask("SHOW TRIGGERS"):
            schema[f"trigger {record['Trigger']}"] = record["Statement"]
        return rows, schema

    def _postgres(self, conn: sa.Connection) -> tuple[dict[str, Any], dict[str, str]]:
        rows = {}
        names = conn.scalars(
            sa.text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        ).all()
        for name in names:
            sql = f'SELECT t::text AS row, t.* FROM "{name}" t'  # nosec B608
            found = conn.execute(sa.text(sql))
            rows[name] = [dict(record) for record in found.mappings()]
            for record in rows[name]:
                record.pop("row")
        command = ("pg_dump", "-s", "-U", "postgres", "-p", str(self.port), DATABASE)
        text = sh("docker", "exec", self.name, *command)
        parts = re.split(r"\n--\n-- Name: ", re.sub(r"\n\\(un)?restrict .*", "", text))
        return rows, {p.split("; Owner")[0]: p.split("\n", 1)[-1] for p in parts[1:]}

    def backup_hashes(self) -> dict[str, str]:
        return {
            path.parent.name: hashlib.sha256(path.read_bytes()).hexdigest()
            for path in self.backups.glob("*/database.sql.zst")
            if (path.parent / "manifest.json").exists()
        }
