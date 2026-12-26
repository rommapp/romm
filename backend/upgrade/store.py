"""Where backups live, which ones are kept, and how far an upgrade got."""

import json
import os
import re
import shutil
from dataclasses import asdict, dataclass, field, fields
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from logger.logger import log
from upgrade.archive import ArchiveCorruptError, TableDigest, file_sha256, fsync_dir
from upgrade.engine import Snapshot
from upgrade.files import JOURNAL_NAME, write_json

DATABASE_FILE = "database.sql.zst"
MANIFEST_FILE = "manifest.json"
STATE_FILE = "state.json"
CONFIG_FILE = "config.yml"
PARTIAL_SUFFIX = ".partial"
_ANONYMOUS_VOLUME = re.compile(r"/volumes/[0-9a-f]{64}/_data")


class Phase(StrEnum):
    IDLE = "idle"
    MIGRATING = "migrating"
    RESTORING = "restoring"


@dataclass
class State:
    phase: Phase = Phase.IDLE
    backup_id: str | None = None
    # The last failure that was undone: which build tried, how often, and why.
    failed_build: str | None = None
    failed_attempts: int = 0
    failed_error: str | None = None
    failed_backup_id: str | None = None
    # Runs in a row that were cut off, such as by a restart.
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

    def write_manifest(self, folder: Path) -> None:
        data = asdict(self) | {"path": None}
        data["snapshot"]["tables"] = {
            name: digest.as_list() for name, digest in self.snapshot.tables.items()
        }
        write_json(folder / MANIFEST_FILE, data)

    @classmethod
    def load(cls, path: Path) -> Backup:
        data: dict[str, Any] = json.loads((path / MANIFEST_FILE).read_text())
        raw = data.pop("snapshot")
        raw["tables"] = {
            name: TableDigest(int(rows), int(checksum, 16))
            for name, (rows, checksum) in raw["tables"].items()
        }
        return cls(**(data | {"path": path, "snapshot": Snapshot(**raw)}))


class Store:
    def __init__(self, root: Path) -> None:
        self.root = root

    def prepare(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self.root.chmod(0o700)
        for leftover in self.root.glob(f"*{PARTIAL_SUFFIX}"):
            shutil.rmtree(leftover, ignore_errors=True)

    def read_state(self) -> State:
        """The saved state, or a blank one, which the database's marker then settles."""
        path = self.root / STATE_FILE
        known = {f.name for f in fields(State)}
        try:
            data = json.loads(path.read_text())
            # Another version of RomM may have written fields this one lacks.
            values = {name: data[name] for name in known & data.keys()}
            return State(**(values | {"phase": Phase(data["phase"])}))
        except FileNotFoundError:
            return State()
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            log.warning(f"Ignoring unreadable {path}: {exc}")
            return State()

    def write_state(self, state: State) -> None:
        write_json(self.root / STATE_FILE, asdict(state))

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
            except (ValueError, KeyError, TypeError) as exc:
                log.warning(f"Skipping unreadable backup {manifest.parent}: {exc}")
        return found

    def get(self, backup_id: str) -> Backup | None:
        path = self.root / backup_id
        return Backup.load(path) if (path / MANIFEST_FILE).exists() else None

    def prune(self, keep: int, protect: set[str | None]) -> int:
        """Delete the oldest backups past `keep`, returning how many went."""
        removed = 0
        for backup in self.backups()[: -max(keep, 1)]:
            if backup.id in protect:
                continue
            shutil.rmtree(backup.path)
            log.info(f"Removed old backup {backup.id}")
            removed += 1
        return removed

    def free_bytes(self) -> int:
        return shutil.disk_usage(self.root).free


def _mounts() -> dict[str, str]:
    """Mount points and where each comes from on the host."""
    try:
        lines = Path("/proc/self/mountinfo").read_text().splitlines()
    except OSError:
        return {}
    return {parts[4]: parts[3] for parts in (line.split(" ") for line in lines)}


def survives_recreation(path: Path) -> bool:
    """Whether `path` is on a volume that outlives this container."""
    if not Path("/.dockerenv").exists() and not Path("/run/.containerenv").exists():
        return True
    mounts = _mounts()
    for folder in (path, *path.parents):
        if (source := mounts.get(str(folder))) is not None:
            return str(folder) != "/" and not _ANONYMOUS_VOLUME.search(source)
    return False


def choose_root(base_path: Path, configured: str | None) -> Path:
    """The configured folder, or the first writable one on a lasting volume."""
    if configured:
        return Path(configured)
    default = base_path / "backups"
    for candidate in (
        default,
        base_path / "assets" / ".backups",
        base_path / "config" / ".backups",
    ):
        parent = candidate if candidate.exists() else candidate.parent
        if (
            parent.exists()
            and os.access(parent, os.W_OK)
            and survives_recreation(parent)
        ):
            return candidate
    return default
