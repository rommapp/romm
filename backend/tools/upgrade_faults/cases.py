"""Every fault, as a label and a function that returns what went wrong."""

import json
import shutil
import time
from collections.abc import Callable, Collection, Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa
from tools.upgrade_faults.lab import DATABASE, USER, mount_disk, sh

from upgrade.engine import MARKER_TABLE, Marker, Phase
from upgrade.locks import lock_key, lock_name
from upgrade.mysql import MySQLEngine

if TYPE_CHECKING:
    from tools.upgrade_faults.__main__ import Trial

type Case = tuple[dict[str, Any], Callable[[], list[str]]]
KB = 1024


GROUPS = ("strikes", "disks", "damage", "containers", "old-release", "rights")


def every(trial: Trial, scale: float, groups: Collection[str]) -> Iterator[Case]:
    def many(count: int) -> int:
        return max(1, round(count * scale))

    made = {
        "strikes": lambda: strikes(trial, many),
        "disks": lambda: full_disks(trial, many),
        "damage": lambda: damage(trial),
        "containers": lambda: two_containers(trial, many),
        "old-release": lambda: old_release_between(trial),
        "rights": lambda: rights_and_locks(trial),
    }
    for group in groups:
        for labels, case in made[group]():
            yield {"group": group} | labels, case


# a, b, c: something is killed at a moment


def strikes(trial: Trial, many: Callable[[int], int]) -> Iterator[Case]:
    counts = {"backup": 3, "migrate": 8, "check": 1, "commit": 3, "undo": 7}
    counts |= {"convert": 2, "files": 2}
    for action, share in (("kill", 1.0), ("term", 0.4), ("database", 0.5)):
        for phase, count in counts.items():
            for point in trial.points(phase, many(max(1, round(count * share)))):
                mode = "fail late" if phase == "undo" else "good"
                fault = point | {"action": action}
                yield (
                    {"fault": action} | point,
                    lambda mode=mode, fault=fault: _struck(trial, mode, fault),  # type: ignore[misc]
                )
    # A second strike while the next start is undoing the first.
    firsts = trial.points("migrate", many(4))
    for first, second in zip(firsts, trial.points("undo", many(4)), strict=True):
        faults = (first | {"action": "kill"}, second | {"action": "kill"})
        labels = {"fault": "kill twice"} | first | {"second": second["event"]}
        yield labels, lambda faults=faults: _struck_twice(trial, *faults)  # type: ignore[misc]


def _struck(trial: Trial, mode: str, fault: dict[str, Any]) -> list[str]:
    trial.lab.run(mode, fault)
    trial.lab.start()
    problems = trial.note_backups()
    # A plain restart next in half of the cases, a build that only undoes in the rest.
    if trial.rng.random() < 0.5:
        problems += trial.undone()
    return problems + trial.completed()


def _struck_twice(
    trial: Trial, first: dict[str, Any], second: dict[str, Any]
) -> list[str]:
    trial.lab.run("good", first)
    trial.lab.run("good", second)
    return trial.note_backups() + trial.undone() + trial.completed()


# d: a disk fills up


def full_disks(trial: Trial, many: Callable[[int], int]) -> Iterator[Case]:
    lab = trial.lab
    places = [
        ("backup", "backups", lab.small, 8 * KB, "good"),
        ("migrate", "database", lab.disk, 0, "good"),
        ("undo", "database", lab.disk, 0, "fail late"),
        ("undo", "backups", lab.small, 0, "fail late"),
        ("migrate", "backups", lab.small, 0, "good"),
        ("migrate", "files", lab.romm, 0, "good"),
        ("undo", "files", lab.romm, 0, "fail late"),
    ]
    for phase, name, folder, leave, mode in places:
        for point in trial.points(phase, many(2)):
            fault = point | {"action": "disk", "folder": str(folder), "leave": leave}
            yield (
                {"fault": f"{name} disk full"} | point,
                lambda name=name, mode=mode, fault=fault: _full_disk(  # type: ignore[misc]
                    trial, name, mode, fault
                ),
            )


def _full_disk(trial: Trial, name: str, mode: str, fault: dict[str, Any]) -> list[str]:
    lab = trial.lab
    if name == "backups":
        lab.env["ROMM_BACKUP_PATH"] = str(lab.small)
    try:
        if name == "files":
            mount_disk(lab.romm, "40m")
            sh(
                "tar",
                "xzf",
                str(lab.source(trial.release) / "romm.tar.gz"),
                "-C",
                str(lab.romm),
            )
            shutil.rmtree(lab.romm / "backups", ignore_errors=True)
            for folder in ("assets", "resources", "config", "library"):
                (lab.romm / folder).mkdir(exist_ok=True)
            config = lab.romm / "config" / "config.yml"
            if not config.exists():
                config.write_text("exclude:\n  platforms: []\n")
            lab.env["ROMM_BACKUP_PATH"] = str(lab.small)
        lab.run(mode, fault)
        lab.empty_balloons()
        lab.start()
        return trial.note_backups() + trial.undone() + trial.completed()
    finally:
        if name == "files":
            lab.restore_romm_folder()


# e: the backup folder is not what it was


def _cut(path: Path) -> None:
    path.write_bytes(path.read_bytes()[: path.stat().st_size // 2])


def _delete(path: Path) -> None:
    shutil.rmtree(path) if path.is_dir() else path.unlink()


def _flip(path: Path) -> None:
    data = bytearray(path.read_bytes())
    data[len(data) // 2] ^= 0xFF
    path.write_bytes(bytes(data))


def damage(trial: Trial) -> Iterator[Case]:
    kinds: dict[str, tuple[str, Callable[[Path], None]]] = {
        "database file cut": ("*/database.sql.zst", _cut),
        "database file flipped": ("*/database.sql.zst", _flip),
        "manifest cut": ("*/manifest.json", _cut),
        "manifest gone": ("*/manifest.json", lambda path: path.unlink()),
        "journal cut": ("*/files.jsonl", _cut),
        "state cut": ("state.json", _cut),
        "state gone": ("state.json", lambda path: path.unlink()),
        "folder gone": ("*", _delete),
    }
    for phase, mode in (("migrate", "good"), ("undo", "fail late")):
        for name, (pattern, harm) in kinds.items():
            point = next(trial.points(phase, 1))
            fault = point | {"action": "kill"}
            yield (
                {"fault": name} | point,
                lambda mode=mode, fault=fault, pattern=pattern, harm=harm: _damaged(  # type: ignore[misc]
                    trial, mode, fault, pattern, harm
                ),
            )
        point = next(trial.points(phase, 1))
        fault = point | {"action": "kill"}
        yield (
            {"fault": "backups read-only"} | point,
            lambda mode=mode, fault=fault: _read_only(trial, mode, fault),  # type: ignore[misc]
        )


def _damaged(
    trial: Trial,
    mode: str,
    fault: dict[str, Any],
    pattern: str,
    harm: Callable[[Path], None],
) -> list[str]:
    """Either the upgrade ends as it should, or nothing is touched until it is mended."""
    lab = trial.lab
    lab.run(mode, fault)
    kept = lab.root / f"{lab.kind}-kept"
    shutil.rmtree(kept, ignore_errors=True)
    shutil.copytree(lab.backups, kept)
    for path in list(lab.backups.glob(pattern)):
        harm(path)
    struck = lab.read()
    if lab.run("good", ROMM_UPGRADE_RETRY="true") == 0:
        return trial.after.problems(lab.read(), trial.volatile)
    problems = [f"refused, but {p}" for p in struck.problems(lab.read())]
    shutil.rmtree(lab.backups, ignore_errors=True)
    shutil.copytree(kept, lab.backups)
    trial.hashes = {}
    return problems + [f"once mended: {p}" for p in trial.undone() + trial.completed()]


def _read_only(trial: Trial, mode: str, fault: dict[str, Any]) -> list[str]:
    lab = trial.lab
    lab.run(mode, fault)
    problems = trial.note_backups()
    lab.lock_backups()
    try:
        code = lab.run("good", ROMM_UPGRADE_RETRY="true")
        now = lab.read()
    finally:
        lab.unlock_backups()
    if code == 0:
        return problems + trial.after.problems(now, trial.volatile)
    problems += [f"read-only: {p}" for p in trial.before.problems(now)]
    return problems + trial.completed()


# f: two containers


def two_containers(trial: Trial, many: Callable[[int], int]) -> Iterator[Case]:
    yield {"fault": "two containers"}, lambda: _two(trial, None)
    for phase, action in (
        ("migrate", "kill"),
        ("undo", "kill"),
        ("migrate", "database"),
        ("undo", "database"),
    ):
        for point in trial.points(phase, many(1)):
            fault = point | {"action": action}
            yield (
                {"fault": f"two containers, {action}"} | point,
                lambda fault=fault: _two(trial, fault),  # type: ignore[misc]
            )


def _two(trial: Trial, fault: dict[str, Any] | None) -> list[str]:
    lab = trial.lab
    mode = "fail late" if fault and fault["phase"] == "undo" else "good"
    fault = fault and fault | {"pid": lab.pid()}
    one = lab.begin(mode, FAULT=json.dumps(fault or {}))
    time.sleep(0.3)
    two = lab.begin("good")
    if fault and fault["action"] == "database":
        lab._revive_when_struck(one)
    codes = [lab.finish(one), lab.finish(two)]
    lab.start()
    problems = trial.note_backups()
    if fault is None:
        if codes != [0, 0]:
            problems.append(f"exit codes {codes}")
        problems += trial.after.problems(lab.read(), trial.volatile)
    if codes[1] == 0:
        problems += trial.after.problems(lab.read(), trial.volatile)
    return problems + trial.completed()


# g: the old release is used in between


def old_release_between(trial: Trial) -> Iterator[Case]:
    for name, how in (("new save", _new_save), ("save written over", _same_save)):
        yield {"fault": f"back to the old release, {name}"}, lambda how=how: _went_back(trial, None, how)  # type: ignore[misc]
        for phase in ("backup", "migrate"):
            # Early enough for the database to still be at the old release.
            point = {"phase": phase, "event": 2, "delay": 0.0}
            yield (
                {"fault": f"cut off, then the old release, {name}"} | point,
                lambda point=point, how=how: _went_back(  # type: ignore[misc]
                    trial, point | {"action": "kill"}, how
                ),
            )


def _new_save(trial: Trial) -> bytes:
    """A save made in the old release, copied from one that is there."""
    lab = trial.lab
    row = lab.admin(
        "SELECT id, rom_id, user_id, file_path FROM saves ORDER BY id LIMIT 1", DATABASE
    )[0]
    columns = [name for name in trial.before.rows["saves"][0] if name != "id"]
    values = ["'since.sav'" if c == "file_name" else c for c in columns]
    if "file_name_no_ext" in columns:
        values[columns.index("file_name_no_ext")] = "'since'"
    lab.admin(
        f"INSERT INTO saves ({', '.join(columns)}) SELECT {', '.join(values)} "  # nosec B608
        f"FROM saves WHERE id = {row[0]}",
        DATABASE,
    )
    content = b"made in the old release"
    path = lab.romm / "assets" / row[3] / "since.sav"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return content


def _same_save(trial: Trial) -> bytes:
    """More progress in a save that was there: the file changes and its row's time."""
    lab = trial.lab
    for save in trial.before.rows["saves"]:
        path = lab.romm / "assets" / save["file_path"] / save["file_name"]
        if path.exists():
            content = b"more progress in the old release"
            path.write_bytes(content)
            lab.admin(
                f"UPDATE saves SET file_size_bytes = {len(content)}, "  # nosec B608
                f"updated_at = CURRENT_TIMESTAMP WHERE id = {save['id']}",
                DATABASE,
            )
            return content
    raise RuntimeError("The fixture has no save with a file")


def _went_back(
    trial: Trial, cut: dict[str, Any] | None, use: Callable[[Trial], bytes]
) -> list[str]:
    lab = trial.lab
    lab.run("good" if cut else "fail late", cut)
    problems = [
        f"before going back: {p}"
        for p in trial.before.problems(lab.read())
        if MARKER_TABLE not in p
    ]
    content = use(trial)
    size = len(content)
    saves = lab.admin("SELECT COUNT(*) FROM saves", DATABASE)[0][0]
    if code := lab.run("good", ROMM_UPGRADE_RETRY="true"):
        problems.append(f"exit code {code}")
    found = lab.admin(
        "SELECT file_path, file_name FROM saves "  # nosec B608
        + (
            "WHERE file_name = 'since.sav'"
            if use is _new_save
            else f"WHERE file_size_bytes = {size}"
        ),
        DATABASE,
    )
    held = [lab.romm / "assets" / path / name for path, name in found]
    if not any(p.is_file() and p.read_bytes() == content for p in held):
        problems.append(f"the newer save is lost: rows {found}")
    if (now := lab.admin("SELECT COUNT(*) FROM saves", DATABASE)[0][0]) != saves:
        problems.append(f"saves went from {saves} to {now}")
    return problems + trial.note_backups()


# h: rights, and what a dead process leaves


def rights_and_locks(trial: Trial) -> Iterator[Case]:
    yield {"fault": "marker of an unknown backup"}, lambda: _unknown_marker(trial)
    yield {"fault": "lock still held for a while"}, lambda: _held_lock(trial)
    yield {"fault": "no rights to change tables"}, lambda: _fewer_rights(trial, "ALTER")
    if trial.lab.mysql:
        yield {"fault": "trigger rights refused"}, lambda: _binlog_refusal(trial)
        for right in ("TRIGGER", "SHOW VIEW", "CREATE VIEW", "DROP"):
            yield (
                {"fault": f"no {right} right"},
                lambda right=right: _fewer_rights(trial, right),  # type: ignore[misc]
            )


def _unknown_marker(trial: Trial) -> list[str]:
    """Refused with nothing changed, until told to carry on without that backup."""
    lab = trial.lab
    engine = sa.create_engine(lab.url(), poolclass=sa.NullPool)
    marker = Marker(Phase.MIGRATING, Path("/gone/20200101-000000"))
    MySQLEngine(engine, frozenset()).write_marker(marker)
    problems = [] if lab.run("good") else ["it was not refused"]
    left = trial.before.problems(lab.read())
    problems += [p for p in left if MARKER_TABLE not in p]
    if code := lab.run("good", ROMM_UPGRADE_WITHOUT_BACKUP="true"):
        problems.append(f"exit code {code}")
    return problems + trial.after.problems(lab.read(), trial.volatile)


def _held_lock(trial: Trial) -> list[str]:
    lab = trial.lab
    engine = sa.create_engine(lab.url(), poolclass=sa.NullPool)
    with engine.connect() as conn:
        conn.exec_driver_sql(
            f"SELECT GET_LOCK('{lock_name('upgrade', DATABASE)}', 0)"
            if lab.mysql
            else f"SELECT pg_advisory_lock({lock_key('upgrade')})"
        )
        process = lab.begin("good")
        time.sleep(6)
        problems = trial.before.problems(lab.read())
    if code := lab.finish(process):
        problems.append(f"exit code {code}")
    return problems + trial.completed()


def _binlog_refusal(trial: Trial) -> list[str]:
    lab = trial.lab
    lab.admin("SET GLOBAL log_bin_trust_function_creators = 0")
    try:
        problems = [] if lab.run("good") else ["it was not refused"]
        problems += trial.before.problems(lab.read())
    finally:
        lab.admin("SET GLOBAL log_bin_trust_function_creators = 1")
    return problems + trial.completed()


def _fewer_rights(trial: Trial, right: str) -> list[str]:
    """Without a right the upgrade needs, it stops with everything still in place."""
    lab = trial.lab
    if lab.mysql:
        lab.admin(f"REVOKE {right} ON `{DATABASE}`.* FROM '{USER}'@'%'")
    else:
        lab.admin("ALTER TABLE roms OWNER TO postgres", DATABASE)
        lab.admin(f"GRANT ALL ON roms TO {USER}", DATABASE)
    before = lab.read()
    try:
        code = lab.run("good")
        now = lab.read()
    finally:
        if lab.mysql:
            lab.admin(f"GRANT ALL PRIVILEGES ON `{DATABASE}`.* TO '{USER}'@'%'")
        else:
            lab.admin(f"ALTER TABLE roms OWNER TO {USER}", DATABASE)
            # As if nothing was ever granted, which REVOKE does not do.
            lab.admin(
                "UPDATE pg_class SET relacl = NULL WHERE relname = 'roms'", DATABASE
            )
    problems = [] if code == 0 else before.problems(now)
    if code == 0:
        problems = trial.after.problems(now, trial.volatile)
    return problems + trial.completed()
