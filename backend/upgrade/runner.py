"""Runs an upgrade: back up, migrate, check, and undo everything if a step fails.

The marker table in the database says which step was under way and which backup it
relies on, so a run killed at any point is settled by the next.
"""

import errno
import hashlib
import os
import re
import shutil
import signal
import subprocess  # nosec B404
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from contextlib import suppress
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
from upgrade.archive import BackupError, file_sha256, read_statements
from upgrade.engine import HALF_RESTORED, Engine, Marker, Phase, family_of
from upgrade.releases import last_release_at
from upgrade.store import (
    CONFIG_FILE,
    DATABASE_FILE,
    Backup,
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
# How long a migration of another process may go on before it counts as left behind.
MIGRATION_WAIT_SECONDS = 1800
LOCK_CHECK_SECONDS = 5
# Tables that show whether RomM was used, by their newest row and these times.
# Migrations merge duplicate ROMs, so the times there prove nothing.
USE_SHOWS_IN: dict[str, tuple[str, ...]] = {
    "roms": (),
    "users": ("last_active", "updated_at"),
    "saves": ("updated_at",),
    "states": ("updated_at",),
    "screenshots": ("updated_at",),
    "collections": ("updated_at",),
}
_ERROR_LINE = re.compile(r"(?:[\w.]*(?:Error|Exception|Interrupt)|FAILED)\b:? ")


TAKEN_OVER = "Another RomM container took this upgrade over. Start RomM again."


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
        self._lock: sa.Connection | None = None
        self._lock_guard = threading.Lock()
        self._lock_released = threading.Event()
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
        self._wait_for_lock()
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
            self._release_lock()

    def restore(self, backup_id: str) -> Backup:
        """Put a chosen backup back, keeping a copy of what it replaces."""
        backup = self.store.get(backup_id)
        if backup is None:
            raise UpgradeError(f"There is no backup called {backup_id}")
        self._refuse_if_unusable(backup)
        self.wait_for_database(60)
        self._wait_for_lock()
        try:
            self._settle_interrupted_run()
            replaced = self.backup(self.engine.revisions())
            log.info(f"The database as it is now is kept as backup {replaced.id}")
            self.engine.write_marker(Marker(Phase.RESTORING, backup.path))
            self.undo(backup)
        finally:
            self._release_lock()
        return backup

    def backup_now(self) -> Backup:
        """Take a backup on request, unless there is an upgrade to settle first."""
        self.wait_for_database(60)
        self._wait_for_lock()
        try:
            if self.engine.read_marker():
                raise UpgradeError(
                    "An upgrade was interrupted. Start RomM to settle it first."
                )
            return self.backup(self.engine.revisions())
        finally:
            self._release_lock()

    # Steps

    def backup(self, revisions: set[str]) -> Backup:
        """Take a backup and prove it can be read back before anything relies on it."""
        try:
            self.store.prepare()
            if backup := self._backup_that_matches(revisions):
                log.info(f"Backup {backup.id} still matches the database")
                self._save_config(backup.path)
                return backup
        except OSError as exc:
            raise self._cannot_write(exc) from exc
        if not survives_recreation(self.store.root):
            log.warning(
                f"{self.store.root} is not on a volume, so backups are lost when the "
                "container is recreated. Mount a folder there or set ROMM_BACKUP_PATH."
            )
        try:
            return self._write_backup(revisions)
        except OSError as exc:
            if exc.errno not in (errno.ENOSPC, errno.EDQUOT):
                raise self._cannot_write(exc) from exc
        log.warning("Not enough space for the backup, removing old ones")
        marker = self.engine.read_marker()
        needed = {marker.backup.name if marker else None, self.state.newer_data_in}
        if self.store.prune(1, needed):
            try:
                return self._write_backup(revisions)
            except OSError as exc:
                if exc.errno not in (errno.ENOSPC, errno.EDQUOT):
                    raise self._cannot_write(exc) from exc
        size = self.engine.size_bytes()
        raise UpgradeError(
            f"There is not enough free space in {self.store.root} to back up the "
            f"database ({_size(size)} before compression, {_size(self.store.free_bytes())} "
            "free). Nothing was changed. Free some space, or set ROMM_BACKUP_PATH to a "
            "folder on a larger disk. If you have your own backup, "
            "ROMM_UPGRADE_WITHOUT_BACKUP=true upgrades without one."
        )

    def _backup_that_matches(self, revisions: set[str]) -> Backup | None:
        """An earlier backup of what the database holds now, such as before a retry."""
        now = None
        for backup in reversed(self.store.backups()):
            # A journal is there while files of its upgrade are still moved.
            if set(backup.revisions) != revisions or backup.journal.exists():
                continue
            if family_of(backup.driver) != self.engine.family or not backup.is_intact():
                continue
            now = now or self.engine.snapshot()
            if backup.snapshot.content_equals(now) and not (
                backup.snapshot.ddl_differences(now)
            ):
                return backup
        return None

    def _save_config(self, folder: Path) -> None:
        if self.settings.config_file.is_file():
            shutil.copy2(self.settings.config_file, folder / CONFIG_FILE)

    def _cannot_write(self, exc: OSError) -> UpgradeError:
        return UpgradeError(
            f"The backup could not be written to {self.store.root}: {exc}. Nothing was "
            "changed. Make that folder writable, or set ROMM_BACKUP_PATH to another."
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
            self.engine.prove(folder / DATABASE_FILE)
            self._save_config(folder)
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
                    own_tables=sorted(self.engine.own_tables),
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
        if others := self.engine.cannot_put_back():
            raise UpgradeError(
                "Other apps built these on RomM's tables, and RomM has no right to make "
                f"them again if the upgrade has to be undone: {', '.join(others)}. "
                "Nothing was changed. Drop them, start RomM again, and make them again "
                "afterwards."
            )
        backup = self.backup(current)
        self._make_sure_of_lock()
        if self.engine.read_marker() or self.engine.revisions() != current:
            raise UpgradeError(TAKEN_OVER)
        self.engine.write_marker(Marker(Phase.MIGRATING, backup.path))
        started = time.monotonic()
        try:
            error = self._migrate_and_check(backup)
            if error is None:
                self._make_sure_of_upgrade(backup)
                self.engine.set_phase(Phase.FINISHED)
        except (sa.exc.DBAPIError, OSError) as exc:
            error = f"{type(exc).__name__}: {exc}"
        if error is not None:
            self._undo_failed_upgrade(backup, error)

        self._finish(backup)
        self.store.prune(self.settings.keep_backups, {backup.id})
        log.info(f"Upgrade finished in {time.monotonic() - started:.0f}s")

    def _migrate_and_check(self, backup: Backup) -> str | None:
        """Why the upgrade can't be accepted, or None when it can."""
        log.info(f"Upgrading the database to RomM {self.target}")
        error = self._run_child(self.settings.migrate_command, backup)
        if error is None and self.engine.revisions() != self.heads:
            error = "The migrations ended before the newest one"
        if error is not None:
            return error
        log.info("Checking the upgraded database")
        return self._run_child((*self.settings.check_command, str(backup.path)), backup)

    def _finish(self, backup: Backup) -> None:
        """Tidy up after an upgrade that was accepted. Safe to run again if killed."""
        files.commit(backup.journal)
        self.engine.drop_marker()
        self._forget_run()

    def _undo_failed_upgrade(self, backup: Backup, error: str) -> None:
        log.error(f"The upgrade failed: {error}")
        newer = self.undo(backup)
        if self.state.failed_build != self.build:
            self.state.failed_attempts = 0
        self.state.failed_build = self.build
        self.state.failed_attempts += 1
        self.state.failed_error = error[-2000:]
        self.state.failed_backup_id = backup.id
        self.state.newer_data_in = newer.id if newer else None
        self.store.write_state(self.state)
        kept = {backup.id, self.state.newer_data_in}
        self.store.prune(self.settings.keep_backups, kept)
        raise UpgradeError(self._failure_message())

    def undo(self, backup: Backup) -> Backup | None:
        """Bring back the database and moved files a backup was taken from.

        Returns a second backup, of what was written since, if anything was.
        """
        log.info(f"Putting everything back from backup {backup.id}")
        self._refuse_if_unusable(backup)
        self.wait_for_database(DATABASE_WAIT_SECONDS)
        self._make_sure_of_upgrade(backup)
        self.engine.end_stray_migration()
        self.engine.own_tables |= set(backup.own_tables)

        newer = None
        revisions = self.engine.revisions()
        if revisions != {HALF_RESTORED} and self._used_since(backup):
            newer = self.backup(revisions)
            log.warning(
                "Something was written to the database since that backup. It goes back "
                f"all the same, and backup {newer.id} keeps the database as it is now."
            )
        now = self.engine.snapshot()
        if backup.snapshot.content_equals(now) and not backup.snapshot.ddl_differences(
            now
        ):
            log.info("The database was not changed")
        else:
            self.engine.set_phase(Phase.RESTORING)
            self.engine.restore(backup.database_file, backup.snapshot)
            self._verify_restored(backup)
        self._put_files_back(backup)
        log.info("Everything is back as it was before the upgrade")
        return newer

    def _put_files_back(self, backup: Backup) -> None:
        """The last part of an undo, for a database that is already back."""
        problems = files.undo(backup.journal)
        for problem in problems:
            log.warning(problem)
        if not problems:
            # What it lists is done, and the backup may serve another try.
            with suppress(OSError):
                backup.journal.unlink(missing_ok=True)
        self.engine.drop_marker()

    def _refuse_if_unusable(self, backup: Backup) -> None:
        backup.check()
        if family_of(backup.driver) != self.engine.family:
            raise UpgradeError(
                f"Backup {backup.id} is of a {backup.driver} database, and this one is "
                f"{self.engine.engine.name}. Nothing was changed."
            )

    def _verify_restored(self, backup: Backup) -> None:
        ours = {name for name in backup.snapshot.tables if self.engine.owns(name)}
        after = self.engine.snapshot(frozenset(ours))
        problems = [
            problem
            for problem in backup.snapshot.differences(after)
            if any(problem.startswith(f"table {name}") for name in ours)
        ]
        if problems:
            self.engine.set_phase(Phase.RESTORING)
            raise UpgradeError(
                "The database does not match its backup after putting it back: "
                + "; ".join(problems[:5])
                + f". The backup is intact in {backup.path}."
            )
        for name in backup.snapshot.ddl_differences(after):
            log.debug(f"The definition of {name} reads differently after the restore")

    # What an earlier run left

    def _settle_interrupted_run(self) -> None:
        marker = self.engine.read_marker()
        if marker is None:
            # A table without a row was cut off before anything else happened.
            self.engine.drop_marker()
            return
        backup = self._marked_backup(marker)
        if marker.phase == Phase.FINISHED:
            if backup:
                self._finish(backup)
            else:
                self.engine.drop_marker()
            return
        if marker.phase == Phase.RESTORED and backup:
            self._put_files_back(backup)
            return
        if backup is None:
            half_restored = marker.phase == Phase.RESTORING
            if self.settings.without_backup and not half_restored:
                log.warning("The interrupted upgrade carries on from where it stopped")
                self.engine.end_stray_migration()
                self.engine.drop_marker()
                return
            raise UpgradeError(
                "The last upgrade was interrupted, and the backup to undo it with is "
                f"missing or damaged: {marker.backup}. Nothing was changed. Put that "
                "folder back and start RomM again, or restore a backup of your own over "
                "the whole database."
                + (
                    " To carry on from where it stopped without one, set "
                    "ROMM_UPGRADE_WITHOUT_BACKUP=true. Files that were moved then stay "
                    "where they are."
                    if not half_restored
                    else ""
                )
            )

        log.warning("The last upgrade was interrupted")
        self.engine.end_stray_migration()
        if (
            marker.phase == Phase.MIGRATING
            and self.engine.revisions() == set(backup.revisions)
            and self._used_since(backup)
        ):
            log.warning(
                "The old version was used since then, so the database stays as it is. "
                f"The backup from before is still in {backup.path}."
            )
            self._put_files_back(backup)
            return
        self.undo(backup)
        if marker.phase == Phase.MIGRATING:
            if self.state.interrupted_build != self.build:
                self.state.interruptions = 0
            self.state.interrupted_build = self.build
            self.state.interruptions += 1
            self.store.write_state(self.state)

    def _marked_backup(self, marker: Marker) -> Backup | None:
        """The backup an interrupted run relies on, if it is still there and good."""
        for path in (marker.backup, self.store.root / marker.backup.name):
            with suppress(OSError, BackupError):
                backup = Backup.load(path)
                if marker.phase == Phase.RESTORED:
                    # Only files are left to do, which takes no more than the journal.
                    files.entries(backup.journal)
                    return backup
                if marker.phase == Phase.FINISHED or backup.is_intact():
                    return backup
        return None

    def _evidence(self) -> dict[str, int]:
        """Values that change when somebody uses RomM, and not when it is upgraded."""
        found = {}
        with self.engine.engine.connect() as conn:
            inspector = sa.inspect(conn)
            for table, times in USE_SHOWS_IN.items():
                if not inspector.has_table(table):
                    continue
                present = {column["name"] for column in inspector.get_columns(table)}
                for column in {"id", *times} & present:
                    newest = conn.scalar(
                        sa.text(f"SELECT MAX({column}) FROM {table}")  # nosec B608
                    )
                    if isinstance(newest, datetime):
                        newest = newest.replace(tzinfo=UTC).timestamp()
                    found[f"{table}.{column}"] = int(newest or 0)
        return found

    def _used_since(self, backup: Backup) -> bool:
        """Whether rows were added, or a user or an asset of theirs changed."""
        before, now = backup.evidence, self._evidence()
        # A column a migration has just added says nothing.
        return any(now[name] > before[name] for name in now.keys() & before.keys())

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
        if (
            self.state.interrupted_build == self.build
            and self.state.interruptions >= MAX_INTERRUPTIONS
        ):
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
        newer = self.state.newer_data_in
        back = (
            "your library, users and saves are as they were."
            if newer is None
            else "the database is as it was before. Something else wrote to it while the "
            "upgrade ran, such as another RomM container, and those changes are only in "
            f"backup {newer}."
        )
        go_back = (
            f"To keep using RomM now, set the image to rommapp/romm:{version}."
            if version
            else "To keep using RomM now, set the image back to the version you had."
        )
        return (
            f"The upgrade to {self.settings.version} failed and was undone: {back} "
            f"{go_back} "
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

    def _forget_run(self) -> None:
        self.state = State(running_version=self.settings.version)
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
        # A known revision says more than the version that ran last, which may be newer.
        return last_release_at(revisions) or self.state.running_version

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
                # A full disk must not end the step that is being recorded.
                with suppress(OSError):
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
        # Not through the logger, which this may have interrupted in mid-line.
        os.write(2, b"Stopped during an upgrade; the next start puts things right\n")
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

    def _wait_for_lock(self) -> None:
        started = time.monotonic()
        while (lock := self._free_lock(started)) is None:
            if time.monotonic() - started >= LOCK_WAIT_SECONDS:
                raise UpgradeError("Another upgrade of this database never finished")
            time.sleep(2)
        # The other container may have finished the job this one was waiting to do.
        self.state = self.store.read_state()
        self._lock = lock
        self._lock_released.clear()
        threading.Thread(target=self._keep_lock, daemon=True).start()

    def _free_lock(self, started: float) -> sa.Connection | None:
        """The lock, once neither another run nor a migration it started is at work."""
        waited = time.monotonic() - started
        lock = self.engine.hold_lock()
        if lock and waited < MIGRATION_WAIT_SECONDS and self.engine.migration_running():
            # Its runner may only have lost the lock, and wants it back.
            lock.close()
            lock = None
        if lock is None and waited < 1:
            log.info("Another RomM container is upgrading this database, waiting")
        return lock

    def _keep_lock(self) -> None:
        """Use the lock's connection now and then, and take the lock again if it broke."""
        while not self._lock_released.wait(LOCK_CHECK_SECONDS):
            with self._lock_guard:
                if not self._lock_released.is_set():
                    self._check_lock()

    def _check_lock(self) -> None:
        with suppress(sa.exc.DBAPIError):
            if self._lock:
                try:
                    self._lock.exec_driver_sql("SELECT 1").close()
                    return
                except sa.exc.DBAPIError:
                    self._close_lock()
            self._lock = self.engine.hold_lock()

    def _close_lock(self) -> None:
        if self._lock:
            with suppress(sa.exc.DBAPIError):
                self._lock.close()
            self._lock = None

    def _release_lock(self) -> None:
        with self._lock_guard:
            self._lock_released.set()
            self._close_lock()

    def _make_sure_of_lock(self) -> None:
        with self._lock_guard:
            self._check_lock()
            if self._lock:
                return
            self._lock_released.set()
        self._wait_for_lock()

    def _make_sure_of_upgrade(self, backup: Backup) -> None:
        """Raise if another container settled this upgrade while the lock was lost."""
        self._make_sure_of_lock()
        marker = self.engine.read_marker()
        if marker is None or marker.backup.name != backup.id:
            raise UpgradeError(TAKEN_OVER)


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
