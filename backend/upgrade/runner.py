"""Runs an upgrade: back up, migrate, check, and undo everything if a step fails.

`state.json` says which step was under way and the marker table says the database is
the one it was under way on, so a run killed at any point is settled by the next.
"""

import errno
import hashlib
import os
import re
import shutil
import signal
import subprocess  # nosec B404
import sys
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import cached_property
from pathlib import Path
from types import FrameType

import sqlalchemy as sa
from alembic.config import Config
from alembic.script import ScriptDirectory

from logger.logger import log
from upgrade import files
from upgrade.archive import file_sha256, read_statements
from upgrade.engine import Engine
from upgrade.releases import last_release_at
from upgrade.store import (
    CONFIG_FILE,
    DATABASE_FILE,
    Backup,
    Phase,
    State,
    Store,
    survives_recreation,
)
from utils.database import (
    TRIGGER_DDL_DENIED,
    trigger_ddl_is_blocked,
    unsupported_server_version,
)

BACKEND = Path(__file__).resolve().parent.parent
# A failure is tried once more in case it was passing; an interruption, such as an
# impatient restart, gets more tries before RomM stops and waits for its owner.
MAX_FAILURES = 2
MAX_INTERRUPTIONS = 5
DATABASE_WAIT_SECONDS = 600
LOCK_WAIT_SECONDS = 3600
LAST_ACTIVE = "last_active"
_ERROR_LINE = re.compile(r"(?:[\w.]*(?:Error|Exception|Interrupt)|FAILED)\b:? ")


class UpgradeError(Exception):
    """The upgrade did not happen. The message is written for the person running RomM."""


@dataclass
class Settings:
    config_file: Path
    version: str
    keep_backups: int = 3
    without_backup: bool = False
    retry: bool = False
    migrate_command: tuple[str, ...] = (
        sys.executable,
        "-m",
        "alembic",
        "upgrade",
        "head",
    )
    check_command: tuple[str, ...] = (sys.executable, "-m", "upgrade.check")


class Runner:
    def __init__(self, engine: Engine, store: Store, settings: Settings) -> None:
        self.engine = engine
        self.store = store
        self.settings = settings
        self.state = store.read_state()
        self._child: subprocess.Popen[str] | None = None
        scripts = ScriptDirectory.from_config(self._alembic_config())
        self.heads = set(scripts.get_heads())
        self.known = {script.revision for script in scripts.walk_revisions()}

    @staticmethod
    def _alembic_config() -> Config:
        config = Config(str(BACKEND / "alembic.ini"))
        config.set_main_option("script_location", str(BACKEND / "alembic"))
        return config

    @property
    def target(self) -> str:
        return f"{self.settings.version} ({', '.join(sorted(self.heads))})"

    @cached_property
    def build(self) -> str:
        """Tells two builds of one version apart, so a fixed one gets its own tries."""
        digest = hashlib.sha256(self.target.encode())
        for script in sorted((BACKEND / "alembic" / "versions").glob("*.py")):
            digest.update(script.read_bytes())
        return digest.hexdigest()[:16]

    # Entry points

    def upgrade(self) -> None:
        """Bring the database to this version, or leave it exactly as it was."""
        signal.signal(signal.SIGTERM, self._terminated)
        self.wait_for_database(60)
        with self.engine.engine.connect() as conn:
            if message := unsupported_server_version(conn.dialect):
                raise UpgradeError(message)
        lock = self._wait_for_lock()
        try:
            self._settle_interrupted_run()
            current = self.engine.revisions()
            if current == self.heads:
                self._remember_version()
                return
            self._refuse_if_newer(current)
            self._refuse_if_held()
            self._refuse_if_triggers_blocked()
            if self.settings.without_backup:
                self._upgrade_without_backup()
            else:
                self._upgrade_behind_backup(current)
        finally:
            lock.close()

    def restore(self, backup_id: str) -> Backup:
        """Put a chosen backup back, keeping a copy of what it replaces."""
        backup = self.store.get(backup_id)
        if backup is None:
            raise UpgradeError(f"There is no backup called {backup_id}")
        backup.check()
        self.wait_for_database(60)
        lock = self._wait_for_lock()
        try:
            self._settle_interrupted_run()
            replaced = self.backup(self.engine.revisions())
            log.info(f"The database as it is now is kept as backup {replaced.id}")
            self.engine.write_marker(backup.id)
            self.undo(backup)
        finally:
            lock.close()
        return backup

    # Steps

    def backup(self, revisions: set[str]) -> Backup:
        """Take a backup and prove it can be read back before anything relies on it."""
        self.store.prepare()
        if not survives_recreation(self.store.root):
            log.warning(
                f"{self.store.root} is not on a volume, so backups are lost when the "
                "container is recreated. Mount a folder there or set ROMM_BACKUP_PATH."
            )
        try:
            return self._write_backup(revisions)
        except OSError as exc:
            if exc.errno not in (errno.ENOSPC, errno.EDQUOT):
                raise
        log.warning("Not enough space for the backup, removing old ones")
        if self.store.prune(1, {self.state.backup_id}):
            try:
                return self._write_backup(revisions)
            except OSError as exc:
                if exc.errno not in (errno.ENOSPC, errno.EDQUOT):
                    raise
        size = self.engine.size_bytes()
        raise UpgradeError(
            f"There is not enough free space in {self.store.root} to back up the "
            f"database ({_size(size)} before compression, {_size(self.store.free_bytes())} "
            "free). Nothing was changed. Free some space, or set ROMM_BACKUP_PATH to a "
            "folder on a larger disk. If you have your own backup, "
            "ROMM_UPGRADE_WITHOUT_BACKUP=true upgrades without one."
        )

    def _write_backup(self, revisions: set[str]) -> Backup:
        started = time.monotonic()
        folder = self.store.new_folder()
        log.info(f"Backing up the database to {folder.parent}")
        try:
            evidence = self._evidence()
            snapshot = self.engine.dump(folder / DATABASE_FILE, _log_progress())
            for warning in snapshot.warnings:
                log.warning(warning)
            if self.settings.config_file.is_file():
                shutil.copy2(self.settings.config_file, folder / CONFIG_FILE)
            for statement in read_statements(folder / DATABASE_FILE, (";",)):
                for _ in statement.copy_lines or ():
                    pass
            backup = self.store.finish(
                folder,
                Backup(
                    path=folder,
                    created_at=datetime.now(UTC).isoformat(timespec="seconds"),
                    revisions=sorted(revisions),
                    version=self._version_of(revisions),
                    driver=self.engine.engine.name,
                    sha256=file_sha256(folder / DATABASE_FILE),
                    snapshot=snapshot,
                    evidence=evidence,
                ),
            )
        except BaseException:
            shutil.rmtree(folder, ignore_errors=True)
            raise
        rows = sum(digest.rows for digest in snapshot.tables.values())
        log.info(
            f"Backup {backup.id} is complete: {len(snapshot.tables)} tables, {rows} rows, "
            f"{_size(backup.size_bytes)}, {time.monotonic() - started:.0f}s"
        )
        return backup

    def _upgrade_behind_backup(self, current: set[str]) -> None:
        backup = self.backup(current)
        self.state.phase = Phase.MIGRATING
        self.state.backup_id = backup.id
        self.store.write_state(self.state)
        self.engine.write_marker(backup.id)

        started = time.monotonic()
        log.info(f"Upgrading the database to RomM {self.target}")
        error = self._run_child(self.settings.migrate_command, backup)
        if error is None and self.engine_revisions_or_none() != self.heads:
            error = "The migrations ended before the newest one"
        if error is None:
            log.info("Checking the upgraded database")
            error = self._run_child(
                (*self.settings.check_command, str(backup.path)), backup
            )
        if error is not None:
            self._undo_failed_upgrade(backup, error)

        self.engine.drop_marker()
        self._forget_run()
        files.commit(backup.journal)
        self.store.prune(self.settings.keep_backups, {backup.id})
        log.info(f"Upgrade finished in {time.monotonic() - started:.0f}s")

    def _undo_failed_upgrade(self, backup: Backup, error: str) -> None:
        log.error(f"The upgrade failed: {error}")
        self.undo(backup)
        if self.state.failed_build != self.build:
            self.state.failed_attempts = 0
        self.state.failed_build = self.build
        self.state.failed_attempts += 1
        self.state.failed_error = error[-2000:]
        self.state.failed_backup_id = backup.id
        self.store.write_state(self.state)
        raise UpgradeError(self._failure_message())

    def undo(self, backup: Backup) -> None:
        """Bring back the database, moved files and config a backup was taken from."""
        log.info(f"Putting everything back from backup {backup.id}")
        backup.check()
        self.state.phase = Phase.RESTORING
        self.state.backup_id = backup.id
        self.store.write_state(self.state)
        self.wait_for_database(DATABASE_WAIT_SECONDS)
        self.engine.end_stray_migration()

        now = self.engine.snapshot()
        if backup.snapshot.content_equals(now) and not backup.snapshot.ddl_differences(
            now
        ):
            log.info("The database was not changed")
        else:
            self.engine.restore(backup.database_file, backup.snapshot)
            self._verify_restored(backup)

        for problem in files.undo(backup.journal):
            log.warning(problem)
        if (saved := backup.path / CONFIG_FILE).exists():
            self._restore_config(saved)
        self.engine.drop_marker()
        self.state.phase = Phase.IDLE
        self.state.backup_id = None
        self.store.write_state(self.state)
        log.info("Everything is back as it was before the upgrade")

    def _verify_restored(self, backup: Backup) -> None:
        ours = {name for name in backup.snapshot.tables if self.engine.owns(name)}
        after = self.engine.snapshot(frozenset(ours))
        problems = [
            problem
            for problem in backup.snapshot.differences(after)
            if any(problem.startswith(f"table {name}") for name in ours)
        ]
        if problems:
            raise UpgradeError(
                "The database does not match its backup after putting it back: "
                + "; ".join(problems[:5])
                + f". The backup is intact in {backup.path}."
            )
        for name in backup.snapshot.ddl_differences(after):
            log.debug(f"The definition of {name} reads differently after the restore")

    def _restore_config(self, saved: Path) -> None:
        target = self.settings.config_file
        try:
            if not target.exists() or target.read_bytes() != saved.read_bytes():
                # Written in place, since a single bind-mounted file can't be replaced.
                target.write_bytes(saved.read_bytes())
        except OSError as exc:
            log.warning(f"Could not put {target} back, a copy is at {saved}: {exc}")

    # What an earlier run left

    def _settle_interrupted_run(self) -> None:
        phase, backup_id = self.state.phase, self.state.backup_id
        marker = self.engine.read_marker()
        if phase == Phase.IDLE and marker and self.store.get(marker):
            # The state was lost, and the marker still names the backup to go back to.
            phase, backup_id = Phase.MIGRATING, marker
        if phase == Phase.IDLE or backup_id is None:
            if marker is not None:
                log.warning(
                    "An earlier upgrade was interrupted and its backup is not here, so "
                    "the upgrade carries on from where it stopped"
                )
                self.engine.drop_marker()
            return

        backup = self.store.get(backup_id)
        if marker != backup_id or backup is None:
            # Finished just before the state was saved, or not the same database.
            if backup and self.engine.revisions() == self.heads:
                files.commit(backup.journal)
            self._forget_run(keep_failures=True)
            self.engine.drop_marker()
            return

        if phase == Phase.MIGRATING and self._used_since(backup):
            log.warning(
                "RomM was used after an upgrade was interrupted, so the newer data is "
                f"kept. The backup from before is still in {backup.path}."
            )
            self.engine.end_stray_migration()
            self._forget_run(keep_failures=True)
            self.engine.drop_marker()
            return

        log.warning("The last upgrade was interrupted")
        self.undo(backup)
        if phase == Phase.MIGRATING:
            self.state.interruptions += 1
            self.store.write_state(self.state)

    def _evidence(self) -> dict[str, int]:
        """Values that only move this way when somebody uses RomM."""
        found = {}
        for table in ("users", "roms", "saves", "states", "screenshots", "collections"):
            newest_id = f"SELECT MAX(id) FROM {table}"  # nosec B608
            try:
                newest = self.engine.scalar(newest_id)
            except sa.exc.DBAPIError:
                continue
            found[table] = int(newest or 0)
        try:
            seen = self.engine.scalar("SELECT MAX(last_active) FROM users")
        except sa.exc.DBAPIError:
            seen = None
        if isinstance(seen, datetime):
            # Without the hour: a migration to a zoned type may shift it by the offset.
            found[LAST_ACTIVE] = (seen.minute * 60 + seen.second) % 900
        return found

    def _used_since(self, backup: Backup) -> bool:
        """Whether rows were added or a user was active; migrations only remove rows."""
        now = self._evidence()
        before = backup.evidence
        if any(now[name] > before[name] for name in now.keys() & before.keys()):
            return True
        return LAST_ACTIVE in now and now[LAST_ACTIVE] != before.get(LAST_ACTIVE)

    # Refusals

    def _refuse_if_newer(self, current: set[str]) -> None:
        unknown = current - self.known
        if not unknown:
            return
        backups = [b for b in self.store.backups() if set(b.revisions) <= self.known]
        hint = (
            f" To go back instead, run `python3 -m upgrade restore {backups[-1].id}` "
            "with the newer version."
            if backups
            else ""
        )
        raise UpgradeError(
            f"This database was made by a newer RomM ({', '.join(sorted(unknown))}) than "
            f"this one ({self.settings.version}). Nothing was changed. Start the newer "
            f"version again.{hint}"
        )

    def _refuse_if_held(self) -> None:
        if self.settings.retry:
            return
        if (
            self.state.failed_build == self.build
            and self.state.failed_attempts >= MAX_FAILURES
        ):
            raise UpgradeError(
                self._failure_message()
                + " RomM will not try this version again by itself. To try anyway, set "
                "ROMM_UPGRADE_RETRY=true."
            )
        if self.state.interruptions >= MAX_INTERRUPTIONS:
            raise UpgradeError(
                f"The upgrade was interrupted {self.state.interruptions} times, so it was "
                "stopped. Everything is as it was before. Check that the container has "
                "enough memory and time to start, then set ROMM_UPGRADE_RETRY=true."
            )

    def _refuse_if_triggers_blocked(self) -> None:
        with self.engine.engine.connect() as conn:
            if trigger_ddl_is_blocked(conn):
                raise UpgradeError(TRIGGER_DDL_DENIED)

    def _failure_message(self) -> str:
        backup_id = self.state.failed_backup_id
        backup = self.store.get(backup_id) if backup_id else None
        version = backup.version if backup else None
        go_back = (
            f"To keep using RomM now, set the image to rommapp/romm:{version}."
            if version
            else "To keep using RomM now, set the image back to the version you had."
        )
        return (
            f"The upgrade to {self.settings.version} failed and was undone: your library, "
            f"users and saves are as they were. {go_back} "
            f"The backup and the full log are in {self.store.root / (backup_id or '')}. "
            f"The error was: {self.state.failed_error}."
        )

    # Helpers

    def _upgrade_without_backup(self) -> None:
        log.warning("Upgrading without a backup, as ROMM_UPGRADE_WITHOUT_BACKUP asks")
        # The command comes from Settings, not from user input.
        if subprocess.run(
            self.settings.migrate_command, cwd=BACKEND
        ).returncode:  # nosec B603
            raise UpgradeError(
                "The upgrade failed, and there is no backup to undo it with"
            )
        self._remember_version()

    def _forget_run(self, *, keep_failures: bool = False) -> None:
        self.state = (
            State(
                failed_build=self.state.failed_build,
                failed_attempts=self.state.failed_attempts,
                failed_error=self.state.failed_error,
                failed_backup_id=self.state.failed_backup_id,
                interruptions=self.state.interruptions,
                running_version=self.state.running_version,
            )
            if keep_failures
            else State(running_version=self.settings.version)
        )
        self.store.write_state(self.state)

    def _remember_version(self) -> None:
        if self.state == State(running_version=self.settings.version):
            return
        try:
            self.store.prepare()
            self._forget_run()
        except OSError as exc:
            log.debug(f"Could not note the running version: {exc}")

    def _version_of(self, revisions: set[str]) -> str | None:
        return self.state.running_version or last_release_at(revisions)

    def engine_revisions_or_none(self) -> set[str] | None:
        try:
            return self.engine.revisions()
        except sa.exc.DBAPIError:
            return None

    def _run_child(self, command: tuple[str, ...], backup: Backup) -> str | None:
        """Run a step in its own process, returning why it failed, or None."""
        env = os.environ | {files.JOURNAL_ENV: str(backup.journal)}
        tail: deque[str] = deque(maxlen=40)
        with (backup.path / "upgrade.log").open("a", encoding="utf-8") as record:
            # The command comes from Settings, not from user input.
            self._child = subprocess.Popen(  # nosec B603
                command,
                cwd=BACKEND,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                errors="replace",
            )
            for line in self._child.stdout or ():
                sys.stdout.write(line)
                sys.stdout.flush()
                record.write(line)
                record.flush()
                tail.append(line.rstrip())
            code = self._child.wait()
            self._child = None
        if code == 0:
            return None
        if code < 0:
            return f"The step was stopped by signal {-code}, often a lack of memory"
        return _error_line(tail) or f"The step ended with code {code}"

    def _terminated(self, signum: int, frame: FrameType | None) -> None:
        # The next start undoes this, since a stopping container has only seconds.
        if self._child:
            self._child.kill()
        log.warning("Stopped during an upgrade; the next start puts things right")
        os._exit(128 + signum)

    def wait_for_database(self, seconds: float) -> None:
        deadline = time.monotonic() + seconds
        warned = False
        while True:
            try:
                with self.engine.engine.connect():
                    return
            except sa.exc.OperationalError as exc:
                if time.monotonic() >= deadline:
                    raise UpgradeError(
                        f"The database can't be reached: {exc.orig}"
                    ) from exc
            if not warned:
                log.info("Waiting for the database")
                warned = True
            time.sleep(1)

    def _wait_for_lock(self) -> sa.Connection:
        deadline = time.monotonic() + LOCK_WAIT_SECONDS
        warned = False
        while (lock := self.engine.hold_lock()) is None:
            if not warned:
                log.info("Another RomM container is upgrading this database, waiting")
                warned = True
            if time.monotonic() >= deadline:
                raise UpgradeError("Another upgrade of this database never finished")
            time.sleep(2)
        # The other container may have finished the job this one was waiting to do.
        self.state = self.store.read_state()
        return lock


def _error_line(tail: deque[str]) -> str | None:
    """The line of a traceback or log that says what went wrong."""
    lines = [line.strip() for line in tail if line.strip()]
    for line in reversed(lines):
        if _ERROR_LINE.match(line):
            return line
    return lines[-1] if lines else None


def _size(count: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if count < 1024:
            return f"{count:.0f} {unit}"
        count /= 1024
    return f"{count:.1f} TB"


def _log_progress(every: float = 15) -> Callable[[int, int], None]:
    last = time.monotonic()

    def report(done: int, total: int) -> None:
        nonlocal last
        if time.monotonic() - last >= every:
            last = time.monotonic()
            log.info(f"Backing up: {done} of {total} tables")

    return report
