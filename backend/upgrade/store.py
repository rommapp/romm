"""Where backups live, which ones are kept, and how far an upgrade got."""

import json
import os
import re
import shutil
from dataclasses import asdict, dataclass, field, fields
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from logger.logger import log
from upgrade.archive import (
    ArchiveCorruptError,
    BackupError,
    TableDigest,
    file_sha256,
    fsync_dir,
    make_private,
)
from upgrade.engine import Snapshot
from upgrade.files import JOURNAL_NAME, entries, write_json

DATABASE_FILE = "database.sql.zst"
MANIFEST_FILE = "manifest.json"
STATE_FILE = "state.json"
CONFIG_FILE = "config.yml"
PARTIAL_SUFFIX = ".partial"
# Storage that belongs to one container: a layer, an anonymous volume, a pod's scratch.
_CONTAINER_LAYERS = frozenset({"overlay", "aufs", "fuse.fuse-overlayfs", "tmpfs"})
_CONTAINER_SOURCE = re.compile(r"(?<![0-9a-f])[0-9a-f]{64}(?![0-9a-f])|~empty-dir/")
_OCTAL = re.compile(r"\\([0-7]{3})")


@dataclass
class State:
    """Notes between starts. The database's marker says what there is to undo."""

    # The last failure that was undone: which build tried, how often, and why.
    failed_build: str | None = None
    failed_attempts: int = 0
    failed_error: str | None = None
    failed_backup_id: str | None = None
    # The backup that holds what was written while that failed upgrade ran, if any was.
    newer_data_in: str | None = None
    # Runs of one build in a row that were cut off, such as by a restart.
    interrupted_build: str | None = None
    interruptions: int = 0
    # The last version that started on this library.
    running_version: str | None = None


@dataclass
class Backup:
    path: Path
    created_at: str
    revisions: list[str]
    version: str | None
    driver: str
    sha256: str
    snapshot: Snapshot = field(default_factory=Snapshot)
    evidence: dict[str, int] = field(default_factory=dict)
    # What the version that made the backup calls its own, for an older one's undo.
    own_tables: list[str] = field(default_factory=list)

    @property
    def id(self) -> str:
        return self.path.name

    @property
    def database_file(self) -> Path:
        return self.path / DATABASE_FILE

    @property
    def journal(self) -> Path:
        return self.path / JOURNAL_NAME

    @property
    def size_bytes(self) -> int:
        return self.database_file.stat().st_size

    def check(self) -> None:
        """Raise unless the backup is byte for byte what was written."""
        if file_sha256(self.database_file) != self.sha256:
            raise ArchiveCorruptError(f"{self.database_file} has changed or is damaged")
        entries(self.journal)

    def is_intact(self) -> bool:
        try:
            self.check()
        except (OSError, ArchiveCorruptError) as exc:
            log.warning(f"Backup {self.id} can't be used: {exc}")
            return False
        return True

    def write_manifest(self, folder: Path) -> None:
        data = asdict(self) | {"path": None}
        data["snapshot"]["tables"] = {
            name: digest.as_list() for name, digest in self.snapshot.tables.items()
        }
        write_json(folder / MANIFEST_FILE, data)

    @classmethod
    def load(cls, path: Path) -> Backup:
        try:
            data: dict[str, Any] = json.loads((path / MANIFEST_FILE).read_text())
            raw = data.pop("snapshot")
            raw["tables"] = {
                name: TableDigest(int(rows), int(checksum, 16))
                for name, (rows, checksum) in raw["tables"].items()
            }
            return cls(**(data | {"path": path, "snapshot": Snapshot(**raw)}))
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            raise ArchiveCorruptError(f"{path / MANIFEST_FILE}: {exc}") from exc


class Store:
    def __init__(self, root: Path) -> None:
        # A marker names a backup by its full path.
        self.root = root.absolute()

    def prepare(self) -> None:
        self._make_root()
        for leftover in self.root.glob(f"*{PARTIAL_SUFFIX}"):
            shutil.rmtree(leftover, ignore_errors=True)

    def _make_root(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        make_private(self.root, 0o700)

    def read_state(self) -> State:
        """The saved state, or a blank one."""
        path = self.root / STATE_FILE
        known = {f.name for f in fields(State)}
        try:
            data = json.loads(path.read_text())
            # Another version of RomM may have written fields this one lacks.
            values = {name: data[name] for name in known & data.keys()}
            return State(**values)
        except FileNotFoundError:
            return State()
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            log.warning(f"Ignoring unreadable {path}: {exc}")
            return State()

    def write_state(self, state: State) -> None:
        """Save the notes, which are not worth stopping an upgrade or an undo for."""
        try:
            self._make_root()
            write_json(self.root / STATE_FILE, asdict(state))
        except OSError as exc:
            log.warning(f"Could not write {self.root / STATE_FILE}: {exc}")

    def new_folder(self) -> Path:
        stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        name, number = stamp, 1
        while (self.root / name).exists():
            number += 1
            name = f"{stamp}-{number}"
        folder = self.root / f"{name}{PARTIAL_SUFFIX}"
        folder.mkdir(mode=0o700)
        return folder

    def finish(self, folder: Path, backup: Backup) -> Backup:
        """Give a complete backup its final name; until then it does not count."""
        backup.write_manifest(folder)
        final = folder.with_name(folder.name.removesuffix(PARTIAL_SUFFIX))
        folder.rename(final)
        fsync_dir(self.root)
        backup.path = final
        return backup

    def backups(self) -> list[Backup]:
        """Every complete backup, oldest first."""
        found = []
        for manifest in sorted(self.root.glob(f"*/{MANIFEST_FILE}")):
            if manifest.parent.name.endswith(PARTIAL_SUFFIX):
                continue
            try:
                found.append(Backup.load(manifest.parent))
            except ArchiveCorruptError as exc:
                log.warning(f"Skipping unreadable backup: {exc}")
        return found

    def get(self, backup_id: str) -> Backup | None:
        path = self.root / backup_id
        return Backup.load(path) if (path / MANIFEST_FILE).exists() else None

    def prune(self, keep: int, protect: set[str | None]) -> int:
        """Delete the oldest backups past `keep`, returning how many went."""
        removed = 0
        backups = self.backups()
        kept = backups[-max(keep, 1) :]
        # A damaged backup is no reason to let an older good one go.
        if len(kept) == len(backups) or not any(b.is_intact() for b in reversed(kept)):
            return 0
        for backup in backups[: -len(kept)]:
            if backup.id in protect:
                continue
            try:
                shutil.rmtree(backup.path)
            except OSError as exc:
                log.warning(f"Could not remove old backup {backup.id}: {exc}")
                continue
            log.info(f"Removed old backup {backup.id}")
            removed += 1
        return removed

    def free_bytes(self) -> int:
        return shutil.disk_usage(self.root).free


@dataclass
class _Mount:
    root: str
    kind: str
    source: str


def _mounts() -> dict[str, _Mount]:
    """Each mount point, with what is mounted there and from where on the host."""
    try:
        lines = Path("/proc/self/mountinfo").read_text().splitlines()
    except OSError:
        return {}
    mounts = {}
    for line in lines:
        mount, _, device = line.partition(" - ")
        root, point = (
            _OCTAL.sub(lambda m: chr(int(m[1], 8)), part)
            for part in mount.split(" ")[3:5]
        )
        kind, source = device.split(" ")[:2]
        mounts[point] = _Mount(root, kind, source)
    return mounts


def survives_recreation(path: Path) -> bool:
    """Whether `path` is on a disk or volume that outlives this container."""
    mounts = _mounts()
    path = path.resolve()
    for folder in (path, *path.parents):
        if mount := mounts.get(str(folder)):
            return mount.kind not in _CONTAINER_LAYERS and not (
                _CONTAINER_SOURCE.search(mount.root)
                or _CONTAINER_SOURCE.search(mount.source)
            )
    return True


def choose_root(base_path: Path, configured: str | None) -> Path:
    """The configured folder, or the first writable one on a lasting volume.

    Never one in assets or resources, whose files RomM hands out.
    """
    default = base_path / "backups"
    if configured:
        chosen = Path(configured)
        if chosen.resolve().is_relative_to((base_path / "resources").resolve()):
            raise BackupError(
                f"ROMM_BACKUP_PATH is {chosen}, and everything in the resources folder "
                "can be downloaded without a login. Set it to another folder."
            )
        return chosen
    for candidate in (default, base_path / "config" / ".backups"):
        parent = candidate if candidate.exists() else candidate.parent
        if (
            parent.exists()
            and os.access(parent, os.W_OK)
            and survives_recreation(parent)
        ):
            return candidate
    return default
