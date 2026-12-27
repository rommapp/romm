"""Restores each fixture, runs a checkout's upgrade on it and records what came out."""

import json
import os
import re
import shlex
import shutil
import subprocess  # nosec B404
import tarfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from tools.upgrade_matrix import snapshot
from tools.upgrade_matrix.compare import Comparison
from tools.upgrade_matrix.fixtures import (
    DUMP,
    FILES,
    MANIFEST,
    database_name,
    fixture_dir,
    say,
    variant,
)
from tools.upgrade_matrix.proc import CommandFailed, run
from tools.upgrade_matrix.releases import Release
from tools.upgrade_matrix.servers import Server, start_redis

DEFAULT_COMMAND = "uv run alembic upgrade head"
STEP = re.compile(r"Running upgrade (\S*) -> ([^\s,]+)")
# The exception line of a traceback, or a driver's own message.
ERROR = re.compile(r"^(?:[\w.]+(?:Error|Exception|Exit|Interrupt)\b.*|FAILED:.*)$")

FAILED = "The upgrade failed: "
# Terminal colours, and the prefix of an error in RomM's own log.
COLOUR = r"\x1b\[[0-9;]*m"
NOISE = re.compile(
    rf"^(?:{COLOUR})*ERROR(?:{COLOUR})*:\s*(?:(?:{COLOUR})*\[[^\]]*\])+\s*|{COLOUR}"
)


@dataclass
class Cell:
    release: str
    engine: str
    variant: str
    server: str
    # pass, fail (the upgrade stopped), loss (it finished but data is gone), or error.
    status: str = "error"
    seconds: float = 0.0
    revision_before: str = ""
    revision_after: str | None = None
    failing_revision: str | None = None
    error: str | None = None
    failing_sql: str | None = None
    problems: list[dict[str, Any]] = field(default_factory=list)
    notices: list[dict[str, Any]] = field(default_factory=list)
    log: str = ""


@dataclass(frozen=True)
class Target:
    """The code under test and how it upgrades."""

    checkout: Path
    command: str
    head: str
    label: str
    logs: Path
    work: Path
    fixtures: Path
    timeout: float
    schema_drift: bool

    def execute(
        self, command: str, server: Server, database: str, romm: Path
    ) -> tuple[int, str]:
        environment = {k: v for k, v in os.environ.items() if k != "VIRTUAL_ENV"}
        environment |= server.app_env(database) | {"ROMM_BASE_PATH": str(romm)}
        try:
            result = subprocess.run(  # nosec B603
                shlex.split(command),
                cwd=self.checkout / "backend",
                env=environment,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=self.timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            return (
                124,
                (exc.stdout or b"").decode(errors="replace")
                + "\nTimeoutError: too slow",
            )
        return result.returncode, result.stdout.decode(errors="replace")


def checkout_head(checkout: Path) -> str:
    """The checkout's newest revision; also makes uv build its environment once."""
    environment = {k: v for k, v in os.environ.items() if k != "VIRTUAL_ENV"}
    environment["ROMM_AUTH_SECRET_KEY"] = "0" * 64
    files = run(
        ["uv", "run", "python", "-c", HEAD_SCRIPT],
        cwd=checkout / "backend",
        env=environment,
    )
    return files.split()[-1]


HEAD_SCRIPT = """
from alembic.config import Config
from alembic.script import ScriptDirectory
print(ScriptDirectory.from_config(Config("alembic.ini")).get_current_head())
"""


def describe_checkout(checkout: Path) -> dict[str, Any]:
    commit = run(["git", "-C", str(checkout), "rev-parse", "HEAD"]).strip()
    changes = run(
        ["git", "-C", str(checkout), "status", "--porcelain", "backend"]
    ).splitlines()
    return {"path": str(checkout), "commit": commit, "uncommitted": changes}


def _version(engine: sa.Engine) -> str | None:
    try:
        with engine.connect() as conn:
            return conn.execute(
                sa.text("SELECT version_num FROM alembic_version")
            ).scalar()
    except sa.exc.DBAPIError:
        return None


def _explain(cell: Cell, log: str) -> None:
    lines = [NOISE.sub("", line).rstrip() for line in log.splitlines()]
    steps = [match for line in lines if (match := STEP.search(line))]
    if steps:
        cell.failing_revision = steps[-1][2]
    errors = [line for line in lines if ERROR.match(line)]
    # The upgrade command's own verdict; what follows it can be fallout.
    errors += [
        NOISE.sub("", line[len(FAILED) :]) for line in lines if line.startswith(FAILED)
    ]
    # Tracebacks chain, and the last one is what the user sees.
    cell.error = (
        errors[-1][:600]
        if errors
        else next((line for line in reversed(lines) if line), "")[:600]
    )
    statement = [line for line in lines if line.startswith("[SQL:")]
    cell.failing_sql = statement[-1][:600] if statement else None


def run_cell(
    target: Target, server: Server, release: Release, name: str, options: dict[str, Any]
) -> Cell:
    engine_name = server.spec.engine
    cell = Cell(release.tag, engine_name, name, server.spec.name.split("db-")[-1])
    source = fixture_dir(target.fixtures, name, release.tag)
    database = database_name(
        target.label, server.spec.name.split("db-")[-1], name, release.tag
    )
    romm = target.work / f"{target.label}-{server.spec.name}-{name}-{release.tag}"
    shutil.rmtree(romm, ignore_errors=True)
    romm.mkdir(parents=True)
    engine = server.engine(database)
    try:
        server.create_database(
            database, options.get("charset"), options.get("collation")
        )
        server.restore(database, source / DUMP)
        if engine_name == "postgresql":
            _own_everything(server, database)
        with tarfile.open(source / FILES) as archive:
            archive.extractall(romm, filter="data")
        cell.revision_before = _version(engine) or ""
        before = snapshot.take(engine, romm)

        started = time.monotonic()
        code, log = target.execute(target.command, server, database, romm)
        cell.seconds = round(time.monotonic() - started, 1)
        log_file = target.logs / f"{release.tag}-{cell.variant}-{cell.server}.log"
        log_file.write_text(log)
        cell.log = str(log_file)
        cell.revision_after = _version(engine)
        if code != 0 or cell.revision_after != target.head:
            cell.status = "fail"
            _explain(cell, log)
            if code == 0:
                cell.error = f"exited 0 at {cell.revision_after}, not at {target.head}"
            return cell

        report = Comparison(before, snapshot.take(engine, romm)).run()
        cell.problems, cell.notices = report.problems, report.notices
        probe = f"uv run python {Path(__file__).with_name('orm_probe.py')}"
        _, output = target.execute(probe, server, database, romm)
        found = re.search(r"ORM_PROBE(.*)", output)
        failures = json.loads(found[1]) if found else {"probe": output[-1500:]}
        cell.problems += [
            {"kind": f"ORM cannot load {model}", "count": 1, "examples": [message]}
            for model, message in failures.items()
        ]
        if target.schema_drift:
            code, output = target.execute(
                "uv run alembic check", server, database, romm
            )
            if code != 0:
                drift = [
                    line
                    for line in output.splitlines()
                    if "Detected" in line or "Error" in line
                ]
                cell.notices.append(
                    {
                        "kind": "schema differs from the models",
                        "count": len(drift),
                        "examples": drift[:8],
                    }
                )
        cell.status = "loss" if cell.problems else "pass"
    except Exception as exc:
        cell.error = f"{type(exc).__name__}: {str(exc)[-800:]}"
    finally:
        engine.dispose()
        if not options.get("keep"):
            server.drop_database(database)
            shutil.rmtree(romm, ignore_errors=True)
        line = f"{cell.status:5} {name}/{release.tag} on {cell.server} {cell.seconds}s"
        say(f"{line} {(cell.error or '')[:120]}")
    return cell


def _own_everything(server: Server, database: str) -> None:
    """Fixture dumps already name `romm` as owner; the schema itself does not come along."""
    engine = sa.create_engine(server.url(database, admin=True), poolclass=sa.NullPool)
    with engine.begin() as conn:
        conn.execute(sa.text("ALTER SCHEMA public OWNER TO romm"))


def run_matrix(
    target: Target,
    servers: list[Server],
    releases: list[Release],
    options: dict[str, Any],
    jobs: int,
) -> list[Cell]:
    target.logs.mkdir(parents=True, exist_ok=True)
    start_redis()
    work = []
    for server in servers:
        server.start()
        name = variant(
            server.spec.engine,
            options["fixture_charset"],
            options["fixture_collation"],
            options["via"],
        )
        for release in releases:
            if server.spec.engine not in release.engines:
                continue
            if not (
                fixture_dir(target.fixtures, name, release.tag) / MANIFEST
            ).exists():
                say(f"no fixture for {name}/{release.tag}")
                continue
            work.append((server, release, name))
    with ThreadPoolExecutor(jobs) as pool:
        return list(
            pool.map(
                lambda item: run_cell(target, item[0], item[1], item[2], options), work
            )
        )


def save(
    path: Path, target: Target, cells: list[Cell], options: dict[str, Any]
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    document = {
        "checkout": describe_checkout(target.checkout),
        "command": target.command,
        "head": target.head,
        "options": options,
        "cells": [asdict(cell) for cell in cells],
    }
    path.write_text(
        json.dumps(document, indent=2, default=str, ensure_ascii=False) + "\n"
    )


def table(cells: list[dict[str, Any]]) -> str:
    """Releases down, server variants across."""
    columns = sorted({(c["variant"], c["server"]) for c in cells})
    tags = list(dict.fromkeys(c["release"] for c in cells))
    tags.sort(key=lambda tag: [int(part) for part in tag.split(".")])
    found = {(c["release"], c["variant"], c["server"]): c for c in cells}
    heads = [
        name if name == server.split("-")[0] else f"{name} on {server}"
        for name, server in columns
    ]
    lines = [
        "| release | " + " | ".join(heads) + " |",
        "|---" * (len(columns) + 1) + "|",
    ]
    for tag in tags:
        values = []
        for column in columns:
            cell = found.get((tag, *column))
            if cell is None:
                values.append("")
            elif cell["status"] == "fail":
                values.append(
                    f"fail at {(cell['failing_revision'] or '')[:4] or 'start'}"
                )
            elif cell["status"] == "loss":
                values.append(f"loss ({len(cell['problems'])})")
            else:
                values.append(cell["status"])
        lines.append(f"| {tag} | " + " | ".join(values) + " |")
    return "\n".join(lines)


__all__ = ["CommandFailed", "Target", "checkout_head", "run_matrix", "save", "table"]
