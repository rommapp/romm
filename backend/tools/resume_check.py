"""Stops every migration after each change it makes, then checks this code can finish it.

MariaDB and MySQL commit each schema change, so an upgrade that died under an older
release leaves half a migration behind. For each stop, a database filled at the
revision before is upgraded by the old checkout up to that point, then by this one, and
the outcome is compared with an uninterrupted upgrade: tables, rows and files.

    uv run python tools/resume_check.py --port 23611 --engine mariadb \
        --fixtures <folder>/mariadb --old <old checkout> --work <empty folder>
"""

import argparse
import gc
import gzip
import hashlib
import json
import os
import re
import shutil
import subprocess  # nosec B404
import sys
import tarfile
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from queue import Queue
from typing import IO, Any, cast

import sqlalchemy as sa
from sqlalchemy import event

HERE = Path(__file__).resolve()
OWN_DATABASE = "`{{own database}}`."
REPLY = "RESUME_CHECK "
# So that NOW() reads the same on both sides of a comparison.
FROZEN_CLOCK = "SET timestamp = 1900000000"
NOT_A_CHANGE = {"SELECT", "SHOW", "SET", "DESCRIBE", "DESC", "USE", "WITH", "ANALYZE"}
ROW_CHANGE = {"INSERT", "UPDATE", "DELETE", "REPLACE"}
FILE_EVENTS = {"os.rename", "os.remove", "shutil.copyfile", "shutil.move"}
# A loop moving a file per game stops at this many of its steps.
FILE_STOPS = 3

SAMPLE_ROWS: dict[str, list[dict[str, object]]] = {
    "platforms": [
        {"igdb_id": "18", "sgdb_id": "", "slug": "nes", "fs_slug": "nes", "name": "A"},
        {"igdb_id": "", "sgdb_id": "7", "slug": "gba", "fs_slug": "gb-a", "name": "B"},
    ],
    "roms": [
        {
            "id": number,
            "r_igdb_id": str(number) if number % 2 else "",
            "r_sgdb_id": "",
            "p_slug": "nes" if number % 3 else "gba",
            "file_name": f"Quiet Harbor {number}.bin",
            "file_name_no_tags": f"Quiet Harbor {number}",
            "file_extension": "bin",
            "file_path": "roms/nes",
            "file_size": 1.5,
            "file_size_units": "MB",
            "r_name": f"Quiet Harbor {number}",
            "r_slug": f"quiet-harbor-{number}",
            "has_cover": 1,
            "region": "EU",
            "tags": "[]",
            "multi": 0,
            "files": "[]",
            "url_screenshots": "[]",
            "path_screenshots": "[]",
        }
        for number in range(1, 8)
    ],
    "users": [
        {
            "id": 1,
            "username": "a",
            "hashed_password": "x",  # nosec B105
            "enabled": 1,
            "role": "ADMIN",
        }
    ],
}


class Stopped(BaseException):
    """Raised in place of the next step, as a kill would stop it there."""


# In the checkout under test: applies migrations and can stop part way.


@dataclass
class Steps:
    stop: int | None = None
    seen: list[str] = field(default_factory=list)
    stopped: bool = False
    armed: bool = False

    def reach(self, kind: str, detail: str) -> bool:
        """Count a step, returning whether to stop before it."""
        if not self.armed:
            return False
        if self.stopped or self.stop == len(self.seen):
            self.stopped = True
            return True
        self.seen.append(f"{kind} {detail}")
        return False


def _child() -> None:
    from alembic import command
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    sys.path.insert(0, os.getcwd())
    base = os.environ["ROMM_BASE_PATH"]
    config = Config("alembic.ini")
    scripts = ScriptDirectory.from_config(config)
    ScriptDirectory.from_config = lambda _: scripts
    steps = Steps()

    def on_statement(
        conn: sa.Connection, cursor: Any, statement: str, *_: object
    ) -> None:
        word = statement.lstrip(" \n(").split(None, 1)[0].upper()
        if "alembic_version" in statement:
            if word in ROW_CHANGE and steps.stop is not None:
                steps.stopped = True
                raise Stopped
            return
        if word in NOT_A_CHANGE:
            return
        kind = "rows" if word in ROW_CHANGE else "schema"
        already = steps.stopped
        if steps.reach(kind, " ".join(statement.split())[:150]):
            if kind == "schema" and not already:
                # The server commits earlier rows before it starts on a schema change.
                cursor.execute("COMMIT")
            raise Stopped

    def on_audit(name: str, args: tuple[Any, ...]) -> None:
        if name in FILE_EVENTS and str(args[0]).startswith(base):
            if steps.reach("file", f"{name} {args[0]}"):
                raise Stopped

    @event.listens_for(sa.Engine, "connect")
    def freeze(dbapi_connection: Any, _: object) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute(FROZEN_CLOCK)
        cursor.close()

    event.listen(sa.Engine, "before_cursor_execute", on_statement)
    sys.addaudithook(on_audit)
    for line in sys.stdin:
        request = json.loads(line)
        steps.stop, steps.seen = request["stop"], []
        steps.stopped, steps.armed = False, True
        error = None
        try:
            command.upgrade(config, request["target"])
        except Stopped:
            pass
        except (Exception, SystemExit) as exc:
            error = f"{type(exc).__name__}: {str(exc)[:700]}"
        steps.armed = False
        gc.collect()  # Closes the pool of the engine this run made.
        reply = {"error": error, "stopped": steps.stopped, "steps": steps.seen}
        print(REPLY + json.dumps(reply), flush=True)


# In the parent: databases, comparison and the plan of what to stop where.


@dataclass(frozen=True)
class Options:
    engine: str
    port: int
    password: str
    redis_port: int
    fixtures: Path
    old: Path
    new: Path
    work: Path


class Worker:
    """One database, one RomM folder and a process in each checkout."""

    def __init__(self, options: Options, number: int) -> None:
        self.options = options
        self.database = f"resume_{number}"
        self.romm = options.work / f"romm-{number}"
        self.processes: dict[tuple[Path, bool], subprocess.Popen[str]] = {}
        url = sa.URL.create(
            "mysql+pymysql",
            "root",
            options.password,
            "127.0.0.1",
            options.port,
            query={"charset": "utf8mb4"},
        )
        self.server = sa.create_engine(url, isolation_level="AUTOCOMMIT")

    def _start(self, checkout: Path) -> subprocess.Popen[str]:
        python = checkout / ".venv/bin/python"
        log = (self.options.work / f"{self.database}.log").open("a")
        env = os.environ | {
            "ROMM_DB_DRIVER": self.options.engine,
            "DB_HOST": "127.0.0.1",
            "DB_PORT": str(self.options.port),
            "DB_USER": "root",
            "DB_PASSWD": self.options.password,
            "DB_NAME": self.database,
            "ROMM_BASE_PATH": str(self.romm),
            "ROMM_AUTH_SECRET_KEY": "0" * 64,
            "REDIS_HOST": "127.0.0.1",
            "REDIS_PORT": str(self.options.redis_port),
            "PYTHONPATH": str(checkout / "backend"),
        }
        return subprocess.Popen(  # nosec B603
            [str(python), "-P", str(HERE), "--child"],
            cwd=checkout / "backend",
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=log,
            text=True,
        )

    def upgrade(
        self, checkout: Path, target: str, stop: int | None = None
    ) -> dict[str, Any]:
        # A driver stopped part way can crash later, so that has its own process.
        key = checkout, stop is not None
        process = self.processes.get(key)
        if process is None or process.poll() is not None:
            process = self.processes[key] = self._start(checkout)
        requests, replies = cast(IO[str], process.stdin), cast(IO[str], process.stdout)
        requests.write(json.dumps({"target": target, "stop": stop}) + "\n")
        requests.flush()
        for line in replies:
            if line.startswith(REPLY):
                return cast(dict[str, Any], json.loads(line.removeprefix(REPLY)))
        process.wait()
        return {"error": "the process ended", "stopped": False, "steps": []}

    def _client(self, program: str, *args: str) -> list[str]:
        login = ["-uroot", f"-p{self.options.password}", "-h127.0.0.1", "--skip-ssl"]
        return [program, *login, f"-P{self.options.port}", *args, self.database]

    def empty(self) -> None:
        with self.server.connect() as conn:
            conn.exec_driver_sql(f"DROP DATABASE IF EXISTS {self.database}")
            conn.exec_driver_sql(f"CREATE DATABASE {self.database}")
        shutil.rmtree(self.romm, ignore_errors=True)
        self.romm.mkdir(parents=True)

    def load(self, sql: bytes) -> None:
        sql = sql.replace(OWN_DATABASE.encode(), f"`{self.database}`.".encode())
        command = self._client("mariadb", "--default-character-set=utf8mb4")
        done = subprocess.run(command, input=sql, capture_output=True)  # nosec B603
        if done.returncode:
            raise RuntimeError(done.stderr.decode(errors="replace"))

    def save(self, folder: Path) -> None:
        command = self._client(
            "mariadb-dump",
            "--routines",
            "--triggers",
            "--single-transaction",
            "--hex-blob",
        )
        sql = subprocess.run(
            command, check=True, capture_output=True
        ).stdout  # nosec B603
        shutil.rmtree(folder, ignore_errors=True)
        shutil.copytree(self.romm, folder / "romm")
        own = f"`{self.database}`.".encode()
        (folder / "dump.sql").write_bytes(sql.replace(own, OWN_DATABASE.encode()))

    def restore(self, folder: Path) -> None:
        self.empty()
        self.load((folder / "dump.sql").read_bytes())
        shutil.rmtree(self.romm)
        shutil.copytree(folder / "romm", self.romm)

    def tables(self) -> set[str]:
        with self.server.connect() as conn:
            shown = conn.exec_driver_sql(f"SHOW TABLES FROM {self.database}")
            return set(shown.scalars())

    def contents(self, numbered: set[str]) -> dict[str, list[str]]:
        """Every definition, row and file, as text that compares.

        Outside the tables `numbered` before, ids are given out as rows arrive, so they
        are left out.
        """
        found: dict[str, list[str]] = {}
        with self.server.connect() as conn:
            conn.exec_driver_sql(f"USE {self.database}")
            for name, kind in conn.exec_driver_sql("SHOW FULL TABLES").all():
                create = conn.exec_driver_sql(f"SHOW CREATE TABLE `{name}`").one()[1]
                create = re.sub(r" AUTO_INCREMENT=\d+", "", create)
                create = create.replace(f"`{self.database}`.", "")
                lines = [line.strip(" ,") for line in create.splitlines()]
                columns = [line for line in lines if line.startswith("`")]
                found[f"definition of {name}"] = sorted(lines)
                found[f"column order of {name}"] = columns
                if kind == "VIEW":
                    continue
                query = f"SELECT * FROM `{name}`"  # nosec B608
                rows = conn.exec_driver_sql(query).mappings()  # nosec B608
                found[f"rows of {name}"] = sorted(
                    repr(
                        sorted(
                            (key, value)
                            for key, value in row.items()
                            if name in numbered or key != "id"
                        )
                    )
                    for row in rows
                )
            triggers = conn.execute(
                sa.text(
                    "SELECT trigger_name, action_timing, event_manipulation, "
                    "action_statement FROM information_schema.triggers "
                    "WHERE trigger_schema = :name"
                ),
                {"name": self.database},
            )
            found["triggers"] = sorted(repr(tuple(row)) for row in triggers)
        found["files"] = sorted(
            f"{path.relative_to(self.romm)} {hashlib.md5(path.read_bytes()).hexdigest()}"  # nosec B324
            for path in self.romm.rglob("*")
            if path.is_file()
        )
        return found


def differences(
    expected: dict[str, list[str]], found: dict[str, list[str]]
) -> list[str]:
    problems = []
    for name in sorted(expected.keys() | found.keys()):
        want, have = expected.get(name), found.get(name)
        if want == have:
            continue
        if want is None or have is None:
            problems.append(f"{name}: {'extra' if want is None else 'missing'}")
            continue
        lost = [line for line in want if line not in set(have)]
        added = [line for line in have if line not in set(want)]
        if name == "files" and not lost:
            continue  # A copy nobody refers to does no harm.
        problems.append(
            f"{name}: {len(want)} expected, {len(have)} found, "
            f"lost {[line[:300] for line in lost[:1]]}, added {[line[:300] for line in added[:1]]}"
        )
    return problems


def stops(steps: list[str]) -> Iterator[int]:
    """The steps worth stopping before: each leaves a different state behind."""
    files = [i for i, step in enumerate(steps) if step.startswith("file")]
    keep = {files[len(files) * n // FILE_STOPS] for n in range(FILE_STOPS) if files}
    for index, step in enumerate(steps):
        # Rows alone are rolled back, so only a schema change after them keeps them.
        if step.startswith("schema") and index or index in keep:
            yield index
    if steps:
        yield len(steps)


def _fixtures(folder: Path) -> dict[int, Path]:
    found = {}
    for path in sorted(folder.glob("*/manifest.json"), key=lambda p: p.stat().st_mtime):
        found[int(json.loads(path.read_text())["revision"])] = path.parent
    return found


def prepare(options: Options, revisions: list[str], log: IO[str]) -> None:
    """Keep a filled database at every revision, each made by the old checkout."""
    worker = Worker(options, 0)
    with worker.server.connect() as conn:
        # The fixtures' views belong to this user.
        conn.exec_driver_sql("CREATE USER IF NOT EXISTS 'romm'@'%%' IDENTIFIED BY 'lo'")
        conn.exec_driver_sql("GRANT ALL PRIVILEGES ON *.* TO 'romm'@'%%'")
    fixtures = _fixtures(options.fixtures)
    kept = options.work / "revisions"
    for before, revision in zip(["", *revisions], revisions, strict=False):
        folder = kept / revision
        if (folder / "dump.sql").exists():
            continue
        worker.empty()
        if fixture := fixtures.get(int(revision[:4])):
            worker.load(gzip.decompress((fixture / "dump.sql.gz").read_bytes()))
            with tarfile.open(fixture / "romm.tar.gz") as archive:
                archive.extractall(worker.romm, filter="data")
        else:
            for checkout in (options.old, options.new):
                if before:
                    worker.restore(kept / before)
                error = worker.upgrade(checkout, revision)["error"]
                if error is None:
                    break
                print(f"{checkout} fails at {revision}: {error}", file=log, flush=True)
            else:
                raise SystemExit(f"No database can be made at {revision}")
        if not before:
            with worker.server.connect() as conn:
                conn.exec_driver_sql(f"USE {worker.database}")
                for name, rows in SAMPLE_ROWS.items():
                    for row in rows:
                        table = sa.table(name, *(sa.column(key) for key in row))
                        conn.execute(table.insert().values(row))
        worker.save(folder)


def check(
    worker: Worker, previous: str, revision: str, by_new: bool
) -> list[dict[str, Any]]:
    options = worker.options
    before = options.work / "revisions" / previous
    worker.restore(before)
    numbered = worker.tables()
    clean = worker.upgrade(options.new, revision)
    if clean["error"]:
        return [{"revision": revision, "stop": None, "status": "clean fails"} | clean]
    expected = worker.contents(numbered)
    sources = [(options.new, clean["steps"])]
    if not by_new:
        worker.restore(before)
        old = worker.upgrade(options.old, revision)
        # What the old code can't get past on these rows, tidier ones would.
        sources = [(options.old, old["steps"]), *(sources if old["error"] else [])]
    return [
        _resume(worker, before, revision, interrupted, steps, stop, expected, numbered)
        for interrupted, steps in sources
        for stop in stops(steps)
    ]


def _resume(
    worker: Worker,
    before: Path,
    revision: str,
    interrupted: Path,
    steps: list[str],
    stop: int,
    expected: dict[str, list[str]],
    numbered: set[str],
) -> dict[str, Any]:
    new = worker.options.new
    result: dict[str, Any] = {
        "revision": revision,
        "by": "new" if interrupted == new else "old",
        "stop": stop,
        "of": len(steps),
        "before": steps[stop] if stop < len(steps) else "the version is recorded",
    }
    worker.restore(before)
    half = worker.upgrade(interrupted, revision, stop)
    if half["error"] == "the process ended":
        worker.restore(before)
        half = worker.upgrade(interrupted, revision, stop)
    # An error of the old code's own is as good a way to stop there.
    if not half["stopped"] and not half["error"]:
        return result | {"status": "not reached"}
    resumed = worker.upgrade(new, revision)
    if resumed["error"]:
        return result | {"status": "fail", "error": resumed["error"]}
    problems = differences(expected, worker.contents(numbered))
    if not problems:
        return result | {"status": "pass"}
    onwards = worker.upgrade(new, "head")
    return result | {
        "status": (
            "order"
            if all(p.startswith("column order") for p in problems)
            else "differs"
        ),
        "problems": problems,
        "head": onwards["error"] or "reached",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--engine", choices=("mariadb", "mysql"), required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--password", default="lo")
    parser.add_argument("--redis-port", type=int, default=6379)
    parser.add_argument("--fixtures", type=Path, required=True)
    parser.add_argument("--old", type=Path, required=True, help="the checkout to stop")
    parser.add_argument("--new", type=Path, default=HERE.parents[2])
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--only", help="comma-separated revision numbers")
    parser.add_argument(
        "--by-new", action="store_true", help="stop this checkout, not the old one"
    )
    parser.add_argument("--jobs", type=int, default=2)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    options = Options(
        args.engine,
        args.port,
        args.password,
        args.redis_port,
        args.fixtures,
        args.old.resolve(),
        args.new.resolve(),
        args.work.resolve(),
    )
    files = (options.new / "backend/alembic/versions").glob("[0-9]*.py")
    revisions = sorted(
        re.findall(r'^revision = "(.+)"', path.read_text(), re.M)[0] for path in files
    )
    options.work.mkdir(parents=True, exist_ok=True)
    prepare(options, revisions, sys.stdout)

    only = set(args.only.split(",")) if args.only else None
    pairs = [
        pair
        for pair in zip(revisions, revisions[1:], strict=False)
        if only is None or pair[1][:4] in only
    ]
    idle: Queue[Worker] = Queue()
    for number in range(1, args.jobs + 1):
        idle.put(Worker(options, number))

    def run(pair: tuple[str, str]) -> list[dict[str, Any]]:
        worker = idle.get()
        try:
            try:
                return check(worker, *pair, args.by_new)
            except (sa.exc.DBAPIError, RuntimeError) as exc:
                print(f"Once more after a lost server: {str(exc)[:200]}", flush=True)
                time.sleep(20)
                return check(worker, *pair, args.by_new)
        finally:
            idle.put(worker)

    started = time.monotonic()
    results = []
    with ThreadPoolExecutor(args.jobs) as pool:
        for found in pool.map(run, pairs):
            results += found
            bad = [r for r in found if r["status"] != "pass"]
            if found:
                print(
                    f"{found[0]['revision']}: {len(found)} stops, {len(bad)} bad",
                    flush=True,
                )
            args.output.write_text(json.dumps(results, indent=1))
    counts: dict[str, int] = {}
    for result in results:
        counts[result["status"]] = counts.get(result["status"], 0) + 1
    print(f"{len(results)} stops in {time.monotonic() - started:.0f}s: {counts}")


if __name__ == "__main__":
    _child() if "--child" in sys.argv else main()
