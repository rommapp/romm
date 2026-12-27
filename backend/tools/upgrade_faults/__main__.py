"""`python -m tools.upgrade_faults --fixtures DIR --work DIR --engine mariadb`.

Prints and stores one JSON line per case. A case passes when the database and every
file are as they were before the upgrade, or as an undisturbed upgrade leaves them.
"""

import argparse
import json
import random
import sys
import time
import traceback
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tools.upgrade_faults import cases
from tools.upgrade_faults.lab import ENGINES, Lab, State, start_redis, volatile_columns

RELEASES = {
    "mariadb": ("3.0.0", "3.5.0", "4.0.0", "4.8.0"),
    "mysql": ("3.7.0", "4.0.0", "4.4.1"),
    "postgresql": ("3.7.0", "4.0.0", "4.8.0"),
}


@dataclass
class Event:
    phase: str
    number: int
    at: float


@dataclass
class Trial:
    """One release on one engine: its before, its after, and what can be struck."""

    lab: Lab
    release: str
    rng: random.Random
    before: State = field(init=False)
    after: State = field(init=False)
    volatile: set[tuple[str, str]] = field(init=False)
    # The events of an upgrade that works, and of one that fails and is undone.
    good: list[Event] = field(init=False)
    bad: list[Event] = field(init=False)
    hashes: dict[str, str] = field(default_factory=dict)

    def rehearse(self) -> None:
        self.reset()
        self.before = self.lab.read()
        self.good = self._record("good")
        self.after = self.lab.read()
        self.reset()
        self.bad = self._record("fail late")
        if problems := self.before.problems(self.lab.read()):
            raise RuntimeError(f"A plain failure is not undone: {problems[:9]}")
        if self.lab.run("good"):
            raise RuntimeError(f"No undisturbed upgrade:\n{self.lab.log[-3000:]}")
        self.volatile = volatile_columns(self.after, self.lab.read())
        if problems := self.after.problems(self.lab.read(), self.volatile):
            raise RuntimeError(f"Two upgrades differ: {problems[:9]}")

    def _record(self, mode: str) -> list[Event]:
        log = self.lab.root / f"{self.lab.kind}-events"
        log.unlink(missing_ok=True)
        code = self.lab.run(mode, FAULT_EVENTS=str(log))
        if (code == 0) != (mode == "good"):
            raise RuntimeError(
                f"Rehearsal {mode!r} exited {code}:\n{self.lab.log[-3000:]}"
            )
        fields = (line.split() for line in log.read_text().splitlines())
        return [Event(phase, int(number), float(at)) for phase, number, at in fields]

    def reset(self) -> None:
        self.lab.reset(self.release)
        self.hashes = {}

    def points(self, phase: str, count: int) -> Iterator[dict[str, Any]]:
        """Moments in a phase: half spread over its events, half over its duration."""
        events = [e for e in (*self.good, *self.bad) if e.phase == phase]
        if phase in ("backup", "migrate", "convert", "files", "check"):
            events = [e for e in self.good if e.phase == phase]
        if not events:
            return
        span = events[-1].at - events[0].at
        for index in range(count):
            part = (index + self.rng.random()) / count
            if index % 2:
                event, delay = events[int(part * len(events))], 0.0
            else:
                moment = events[0].at + part * span
                event = [e for e in events if e.at <= moment][-1]
                delay = round(moment - event.at, 4)
            yield {"phase": phase, "event": event.number, "delay": delay}

    # Verdicts

    def note_backups(self) -> list[str]:
        """Backups that are complete now, checked against what they held earlier."""
        now = self.lab.backup_hashes()
        changed = [
            i for i, digest in self.hashes.items() if now.get(i, digest) != digest
        ]
        self.hashes |= now
        return [f"backup {i} was overwritten" for i in changed]

    def undone(self) -> list[str]:
        """The next start is with a build that always fails: only the undo counts."""
        code = self.lab.run("fail now", ROMM_UPGRADE_RETRY="true")
        now = self.lab.read()
        if code == 0:
            return self.after.problems(now, self.volatile) + self.note_backups()
        return [f"undo: {p}" for p in self.before.problems(now)] + self.note_backups()

    def completed(self) -> list[str]:
        """The next start is a plain one, and has to end in a finished upgrade."""
        code = self.lab.run("good", ROMM_UPGRADE_RETRY="true")
        problems = self.after.problems(self.lab.read(), self.volatile)
        problems += self.note_backups()
        return ([f"exit code {code}"] if code else []) + problems


type Case = tuple[dict[str, Any], Callable[[], list[str]]]


def attempt(
    trial: Trial, labels: dict[str, Any], case: Callable[[], list[str]]
) -> dict[str, Any]:
    started = time.monotonic()
    try:
        trial.reset()
        problems = case()
    except Exception:
        problems = [f"harness: {traceback.format_exc()[-1500:]}"]
        trial.lab.start()
    result = {"engine": trial.lab.kind, "release": trial.release} | labels
    result |= {"passed": not problems, "problems": problems[:12]}
    return result | {"seconds": round(time.monotonic() - started, 1)}


def undo_every_release(lab: Lab, report: Callable[[dict[str, Any]], None]) -> None:
    """A plain upgrade that fails at its end, from each release."""
    for release in lab.every_release():
        started = time.monotonic()
        try:
            lab.reset(release)
            before = lab.read()
            code = lab.run("fail late")
            problems = [] if code else ["the upgrade did not fail"]
            if "This build fails after its last migration" not in lab.log:
                problems.append("it stopped before the end")
            problems += before.problems(lab.read())
        except Exception:
            problems = [f"harness: {traceback.format_exc()[-1500:]}"]
        report(
            {"engine": lab.kind, "release": release, "group": "every-release"}
            | {"fault": "plain failure", "passed": not problems}
            | {"problems": problems[:12]}
            | {"seconds": round(time.monotonic() - started, 1)}
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixtures", type=Path, required=True)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--out", type=Path, help="results, instead of the work folder")
    parser.add_argument("--engine", choices=ENGINES, required=True)
    parser.add_argument("--releases", type=lambda text: text.split(","))
    parser.add_argument(
        "--groups", nargs="+", choices=cases.GROUPS, default=cases.GROUPS
    )
    parser.add_argument("--faults", type=lambda text: text.split(","))
    parser.add_argument("--phases", type=lambda text: text.split(","))
    parser.add_argument(
        "--every-release",
        action="store_true",
        help="only undo a plain failure, from every release in the fixtures",
    )
    parser.add_argument("--scale", type=float, default=1.0, help="more or fewer points")
    parser.add_argument("--seed", type=int, default=1)
    args = parser.parse_args()

    args.work.mkdir(parents=True, exist_ok=True)
    out_folder = args.out or args.work
    logs = out_folder / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    start_redis()
    lab = Lab(args.engine, args.work, args.fixtures)
    lab.start()
    failed = 0

    def report(result: dict[str, Any]) -> None:
        nonlocal failed
        line = json.dumps(result, ensure_ascii=False)
        print(line[:600], flush=True)
        with (out_folder / f"{args.engine}.jsonl").open("a") as out:
            out.write(line + "\n")
        if not result["passed"]:
            failed += 1
            told = [v for k, v in result.items() if k not in ("passed", "problems")]
            name = "-".join(map(str, told)).replace("/", "-")
            (logs / f"{name[:150]}.log").write_text(lab.log)

    if args.every_release:
        undo_every_release(lab, report)
        return 1 if failed else 0
    for release in args.releases or RELEASES[args.engine]:
        trial = Trial(lab, release, random.Random(args.seed))  # nosec B311
        trial.rehearse()
        for labels, case in cases.every(trial, args.scale, args.groups):
            if args.faults and labels["fault"] not in args.faults:
                continue
            if args.phases and labels.get("phase") not in args.phases:
                continue
            report(attempt(trial, labels, case))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
