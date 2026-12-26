"""File moves a migration makes, written down first so an undo can reverse them.

A move is a rename and a delete is a move to a holding folder on the same disk, so
neither needs free space. Outside an upgrade run they act directly.
"""

import json
import os
import shutil
from collections.abc import Iterable
from pathlib import Path
from typing import Final

from logger.logger import log
from upgrade.archive import fsync_dir

# Set by the runner for the migration process.
JOURNAL_ENV: Final = "ROMM_UPGRADE_FILE_JOURNAL"
JOURNAL_NAME: Final = "files.jsonl"
HOLDING_PREFIX: Final = ".romm-upgrade-"


def _journal() -> Path | None:
    path = os.environ.get(JOURNAL_ENV)
    return Path(path) if path else None


def _write_down(journal: Path, entries: Iterable[dict[str, str]]) -> None:
    with journal.open("a", encoding="utf-8", errors="surrogateescape") as stream:
        for entry in entries:
            stream.write(json.dumps(entry) + "\n")
        stream.flush()
        os.fsync(stream.fileno())


def move_all(moves: Iterable[tuple[Path, Path]]) -> list[tuple[Path, Path]]:
    """Rename each source to its destination, returning the moves that were made.

    A missing source or an occupied destination is left alone, so a second run over
    the same list only finishes what the first one did not.
    """
    wanted = [
        (source, target)
        for source, target in moves
        if source != target and source.exists() and not target.exists()
    ]
    journal = _journal()
    if journal and wanted:
        _write_down(journal, ({"from": str(s), "to": str(t)} for s, t in wanted))
    done = []
    for source, target in wanted:
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists():
                continue
            source.rename(target)
            done.append((source, target))
        except OSError as exc:
            log.error(f"Could not move {source} to {target}: {exc}")
    return done


def copy_all(copies: Iterable[tuple[Path, Path]]) -> None:
    """Copy each source to its destination, leaving an existing destination alone."""
    wanted = [(s, t) for s, t in copies if s.is_file() and not t.exists()]
    journal = _journal()
    if journal and wanted:
        _write_down(journal, ({"made": str(target)} for _, target in wanted))
    for source, target in wanted:
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
        except OSError as exc:
            log.error(f"Could not copy {source} to {target}: {exc}")


def remove(path: Path, root: Path) -> None:
    """Delete a file or folder under `root`, for good only once the upgrade is through."""
    if not path.exists():
        return
    journal = _journal()
    if journal is None:
        shutil.rmtree(path) if path.is_dir() else path.unlink()
        return
    holding = root / f"{HOLDING_PREFIX}{journal.parent.name}"
    number = len(list(holding.iterdir())) if holding.exists() else 0
    move_all([(path, holding / f"{number:06d}-{path.name}")])


def _entries(journal: Path) -> list[tuple[Path | None, Path]]:
    """What was written down: a move's two ends, or None and the copy that was made."""
    if not journal.exists():
        return []
    entries: list[tuple[Path | None, Path]] = []
    with journal.open(encoding="utf-8", errors="surrogateescape") as stream:
        for line in stream:
            # Only the last line can be cut short, and its move had not started.
            if not line.endswith("\n"):
                break
            entry = json.loads(line)
            if "made" in entry:
                entries.append((None, Path(entry["made"])))
            else:
                entries.append((Path(entry["from"]), Path(entry["to"])))
    return entries


def undo(journal: Path) -> list[str]:
    """Put every moved file back, newest move first, and list what could not go back."""
    problems = []
    for source, target in reversed(_entries(journal)):
        if not target.exists():
            continue
        if source is None:
            target.unlink()
            continue
        if source.exists():
            # An empty folder may have been made again in its place.
            try:
                source.rmdir()
            except OSError:
                problems.append(f"{source} exists again, so {target} stays")
                continue
        try:
            source.parent.mkdir(parents=True, exist_ok=True)
            target.rename(source)
        except OSError as exc:
            problems.append(f"{target} could not go back to {source}: {exc}")
    _drop_holding(journal, only_empty=True)
    return problems


def commit(journal: Path) -> None:
    """Delete for good what the migrations removed."""
    _drop_holding(journal, only_empty=False)


def _drop_holding(journal: Path, *, only_empty: bool) -> None:
    name = f"{HOLDING_PREFIX}{journal.parent.name}"
    folders = {t.parent for _, t in _entries(journal) if t.parent.name == name}
    for folder in folders:
        try:
            folder.rmdir() if only_empty else shutil.rmtree(folder)
        except OSError as exc:
            if folder.exists():
                log.warning(f"Could not remove {folder}: {exc}")


def write_json(path: Path, data: object) -> None:
    """Replace `path` in one step, so a crash leaves the old or the new content."""
    temporary = path.with_name(f"{path.name}.tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        os.fchmod(stream.fileno(), 0o600)
        json.dump(data, stream, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)
    fsync_dir(path.parent)
