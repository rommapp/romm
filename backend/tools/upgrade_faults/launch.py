"""Runs the upgrade, or one of its child steps, and strikes at a chosen event.

An event is a statement, a file change or a backup write, counted per phase, so a
strike lands at the same place each time and even the shortest phase can be hit.
"""

import json
import os
import signal
import subprocess  # nosec B404
import sys
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Any

import sqlalchemy as sa

FAULT = json.loads(os.environ.get("FAULT") or "{}")
EVENT_LOG = os.environ.get("FAULT_EVENTS")
AUDITED = {"os.rename", "os.remove", "os.mkdir", "os.rmdir", "shutil.copyfile"}
RUNNER_PID = int(os.environ.setdefault("FAULT_RUNNER_PID", str(os.getpid())))

phase = "start"
counts: Counter[str] = Counter()


def fill(folder: str, leave: int) -> None:
    """Leave `leave` bytes free on the disk that holds `folder`."""
    stats = os.statvfs(folder)
    with open(Path(folder) / "balloon", "ab") as balloon:
        size = stats.f_bavail * stats.f_frsize - leave
        if size > 0:
            os.posix_fallocate(balloon.fileno(), balloon.tell(), size)


def strike() -> None:
    match FAULT["action"]:
        case "kill":
            os.killpg(os.getpgid(RUNNER_PID), signal.SIGKILL)
        case "term":
            # What `docker stop` does: a signal, ten seconds, then the end.
            group = os.getpgid(RUNNER_PID)
            subprocess.Popen(  # nosec B602 B607
                f"sleep 10; kill -9 -- -{group}", shell=True, start_new_session=True
            )
            os.kill(RUNNER_PID, signal.SIGTERM)
        case "database":
            os.kill(FAULT["pid"], signal.SIGKILL)
        case "disk":
            fill(FAULT["folder"], FAULT["leave"])


def event() -> None:
    counts[phase] += 1
    if EVENT_LOG:
        with open(EVENT_LOG, "a") as log:
            log.write(f"{phase} {counts[phase]} {time.monotonic()}\n")
    if (phase, counts[phase]) == (FAULT.get("phase"), FAULT.get("event")):
        if delay := FAULT.get("delay"):
            threading.Timer(delay, strike).start()
        else:
            strike()


def _audit(name: str, args: tuple[Any, ...]) -> None:
    if name in AUDITED and phase != "start":
        event()


def _before(function: Any) -> Any:
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        event()
        return function(*args, **kwargs)

    return wrapper


def _in_phase(function: Any, name: str) -> Any:
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        global phase
        before, phase = phase, name
        event()
        try:
            return function(*args, **kwargs)
        finally:
            phase = before

    return wrapper


def count_events() -> None:
    from upgrade.archive import ArchiveWriter

    sys.addaudithook(_audit)
    sa.event.listen(sa.Engine, "before_cursor_execute", lambda *args: event())
    ArchiveWriter.statement = _before(ArchiveWriter.statement)  # type: ignore[method-assign]


def run() -> int:
    from upgrade import runner as module
    from upgrade.__main__ import build_engine, main

    global phase
    kind: Any = type(build_engine())
    for name in ("_run", "_rows"):
        setattr(kind, name, staticmethod(_before(getattr(kind, name))))
    module.DATABASE_WAIT_SECONDS = 60
    real: Any = module.Runner
    real.backup = _in_phase(real.backup, "backup")
    real.undo = _in_phase(real.undo, "undo")
    run_child = real._run_child

    def child(self: Any, command: tuple[str, ...], backup: Any) -> str | None:
        global phase
        is_check = "upgrade.check" in command
        step = ("check", command[-1]) if is_check else ("migrate",)
        error: str | None = run_child(self, (sys.executable, __file__, *step), backup)
        phase = "commit" if is_check and error is None else "between"
        return error

    real._run_child = child
    count_events()
    sys.argv = ["upgrade"]
    return main()


def migrate() -> None:
    from alembic.config import main

    from upgrade import charset, files

    global phase
    phase = "migrate"
    mode = os.environ.get("FAULT_MODE", "good")
    if mode == "fail now":
        raise RuntimeError("This build always fails")
    count_events()
    charset.widen_text = _in_phase(charset.widen_text, "convert")
    for name in ("move_all", "copy_all"):
        setattr(files, name, _in_phase(getattr(files, name), "files"))
    event()
    main(["upgrade", "head"])
    if mode == "fail late":
        raise RuntimeError("This build fails after its last migration")


def check() -> int:
    from upgrade.check import main

    global phase
    phase = "check"
    count_events()
    event()
    sys.argv = ["check", sys.argv[2]]
    return main()


if __name__ == "__main__":
    sys.path.insert(0, os.getcwd())
    sys.exit({"run": run, "migrate": migrate, "check": check}[sys.argv[1]]())
