"""Ten people browse for a number of seconds, first alone and then during a scan.

`ten_users SECONDS ROUNDS` uses two API workers. Add `--low-memory` for one worker
on two pinned CPU cores, during a scan only, or `--non-stop` for no pause between
requests. Needs `oha` and, for the servers' memory,
the containers named by POC_POSTGRES_CONTAINER and POC_MARIADB_CONTAINER.
"""

import argparse
import json
import subprocess  # nosec B404 - fixed commands, no shell
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

from tools.sqlite_poc import common

PORT = 8097
BASE = f"http://127.0.0.1:{PORT}/api/roms"
VIEW = "limit=72&offset=0&order_by=&order_dir=asc&group_by_meta_id=true"
SECONDS_BETWEEN_REQUESTS = 2
LOW_MEMORY_CORES = "0,1"
CLIENT_CORES = "4-7"
SCAN_LEAD_S = 5

SIGN_IN = """
from datetime import timedelta
from sqlalchemy import func, select
from handler.auth.base_handler import oauth_handler
from handler.database.base_handler import sync_session
from models.rom import Rom, RomUser
from models.user import User
with sync_session.begin() as session:
    user = session.scalars(select(User).join(RomUser, RomUser.user_id == User.id)
        .group_by(User.id).order_by(func.count().desc(), User.id).limit(1)).one()
    platform = session.scalar(select(Rom.platform_id).group_by(Rom.platform_id)
        .order_by(func.count().desc(), Rom.platform_id).limit(1))
    rom = session.scalar(select(func.min(Rom.id)).where(Rom.igdb_id.isnot(None)))
    claims = {"sub": user.username, "iss": "romm:oauth", "scopes": " ".join(user.oauth_scopes)}
print(platform, rom, oauth_handler.create_access_token(data=claims, expires_delta=timedelta(hours=1)))
"""


def _pss_mb(pid: int) -> float:
    try:
        lines = Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines()
        own = next(int(line.split()[1]) for line in lines if line.startswith("Pss:"))
        children = Path(f"/proc/{pid}/task/{pid}/children").read_text().split()
    except (OSError, StopIteration):
        return 0.0
    return own / 1024 + sum(_pss_mb(int(child)) for child in children)


def _container_stat(engine: str) -> Path | None:
    if engine == "sqlite":
        return None
    container = subprocess.run(  # nosec B603 B607
        ["docker", "inspect", "--format", "{{.Id}}", common.container(engine)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    return Path(f"/sys/fs/cgroup/system.slice/docker-{container}.scope/memory.stat")


def _database_mb(stat: Path | None) -> float:
    if stat is None:
        return 0.0
    values = dict(line.split() for line in stat.read_text().splitlines())
    return (int(values["anon"]) + int(values["shmem"])) / 1024**2


def _people(platform: str, rom: str) -> dict[str, tuple[int, list[str]]]:
    save = ["-m", "PUT", "-T", "application/json", "-d", "{}"]
    return {
        "gallery": (3, [f"{BASE}?{VIEW}"]),
        "platform": (2, [f"{BASE}?{VIEW}&platform_ids={platform}"]),
        "search": (2, [f"{BASE}?{VIEW}&search_term=as"]),
        "detail": (2, [f"{BASE}/{rom}"]),
        "save": (1, [*save, f"{BASE}/{rom}/props?update_last_played=true"]),
    }


def _browse(
    token: str, people: dict[str, Any], seconds: int, non_stop: bool
) -> dict[str, Any]:
    def pace(count: int) -> list[str]:
        rate = str(count / SECONDS_BETWEEN_REQUESTS)
        return [] if non_stop else ["-q", rate, "--latency-correction"]

    running = {
        name: subprocess.Popen(  # nosec B603 B607
            [
                *["taskset", "-c", CLIENT_CORES, "oha", "-z", f"{seconds}s", "-w"],
                *["-c", str(count), *pace(count)],
                *["--no-tui", "--output-format", "json"],
                *["-H", f"Authorization: Bearer {token}", *arguments],
            ],
            stdout=subprocess.PIPE,
            text=True,
        )
        for name, (count, arguments) in people.items()
    }
    outcome = {}
    for name, process in running.items():
        body = json.loads(process.communicate()[0])
        codes = body["statusCodeDistribution"]
        outcome[name] = {
            "requests": sum(codes.values()),
            "failed": sum(count for code, count in codes.items() if code != "200")
            + sum(body["errorDistribution"].values()),
            "p50_ms": round((body["latencyPercentiles"]["p50"] or 0) * 1000),
            "p95_ms": round((body["latencyPercentiles"]["p95"] or 0) * 1000),
        }
    return outcome


def _phase(
    engine: str,
    server: subprocess.Popen[bytes],
    stat: Path | None,
    token: str,
    people: dict[str, Any],
    seconds: int,
    pinned: list[str],
    scanning: bool,
    non_stop: bool,
) -> dict[str, Any]:
    writer = None
    if scanning:
        module = ["-m", "tools.sqlite_poc.scan_writer"]
        lasting = str(seconds + SCAN_LEAD_S + 1)
        writer = subprocess.Popen(  # nosec B603 B607
            [*pinned, sys.executable, *module, engine, lasting],
            cwd=common.BACKEND,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        time.sleep(SCAN_LEAD_S)
    stop, samples = threading.Event(), []

    def watch() -> None:
        while not stop.wait(1):
            common.flush_cache()
            scan_mb = _pss_mb(writer.pid) if writer else 0.0
            samples.append((_pss_mb(server.pid), scan_mb, _database_mb(stat)))

    watcher = threading.Thread(target=watch)
    watcher.start()
    try:
        requests = _browse(token, people, seconds, non_stop)
    finally:
        stop.set()
        watcher.join()
    peak = [round(value) for value in max(samples, key=sum)]
    result = {
        "requests": requests,
        "peak_mb": dict(zip(("app", "scan", "database"), peak, strict=True)),
    }
    if writer:
        out, err = writer.communicate()
        result["scan"] = json.loads(out) if out.strip() else {"crashed": err[-600:]}
    return result


def _wait_for(server: subprocess.Popen[bytes]) -> None:
    for _ in range(120):
        if server.poll() is not None:
            break
        try:
            urllib.request.urlopen(  # nosec B310 - a fixed local address
                f"http://127.0.0.1:{PORT}/api/heartbeat", timeout=2
            )
            return
        except OSError:
            time.sleep(0.5)
    raise RuntimeError("the server did not start")


def run(
    engine: str, seconds: int, low_memory: bool = False, non_stop: bool = False
) -> dict[str, Any]:
    env = common.environment(engine)
    pinned = ["taskset", "-c", LOW_MEMORY_CORES] if low_memory else []
    signed_in = subprocess.run(  # nosec B603 B607
        [sys.executable, "-c", SIGN_IN],
        env=env,
        cwd=common.BACKEND,
        capture_output=True,
        text=True,
        check=True,
    )
    platform, rom, token = signed_in.stdout.split()[-3:]
    server = subprocess.Popen(  # nosec B603 B607
        [
            *[*pinned, sys.executable, "-m", "uvicorn", "main:app"],
            *["--port", str(PORT), "--workers", "1" if low_memory else "2"],
            *["--log-level", "error", "--no-access-log"],
        ],
        env=env,
        cwd=common.BACKEND,
    )
    try:
        _wait_for(server)
        time.sleep(2)
        stat, people = _container_stat(engine), _people(platform, rom)
        rest = {
            "app": round(_pss_mb(server.pid)),
            "database": round(_database_mb(stat)),
        }
        phases = {"scanning": True} if low_memory else {"idle": False, "scanning": True}
        return {"rest_mb": rest} | {
            name: _phase(
                engine, server, stat, token, people, seconds, pinned, scanning, non_stop
            )
            for name, scanning in phases.items()
        }
    finally:
        server.terminate()
        server.wait(timeout=30)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("seconds", type=int)
    parser.add_argument("rounds", type=int)
    parser.add_argument("--low-memory", action="store_true")
    parser.add_argument("--non-stop", action="store_true")
    options = parser.parse_args()
    results: dict[str, list[dict[str, Any]]] = {engine: [] for engine in common.ENGINES}
    for number in range(options.rounds):
        for engine in common.ENGINES[:: -1 if number % 2 else 1]:
            outcome = run(engine, options.seconds, options.low_memory, options.non_stop)
            results[engine].append(outcome)
            print(f"round {number} {engine}: {json.dumps(outcome)[:1500]}", flush=True)
    name = "low-memory" if options.low_memory else "ten-users"
    common.save(f"{name}-non-stop" if options.non_stop else name, results)


if __name__ == "__main__":
    main()
