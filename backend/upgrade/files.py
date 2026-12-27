"""File moves a migration makes, written down first so an undo can reverse them.

A move is a rename and a delete is a move to a holding folder on the same disk, so
neither needs free space. Outside an upgrade run they act directly.
"""

import json
import os
import shutil
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from enum import StrEnum
from filecmp import cmp
from pathlib import Path
from typing import Final

from logger.logger import log
from upgrade.archive import ArchiveCorruptError, BackupError, fsync_dir, make_private

# Set by the runner for the migration process.
JOURNAL_ENV: Final = "ROMM_UPGRADE_FILE_JOURNAL"
JOURNAL_NAME: Final = "files.jsonl"
HOLDING_PREFIX: Final = ".romm-upgrade-"
PARTIAL_NAME: Final = ".romm-upgrade-copy"


def _journal() -> Path | None:
    path = os.environ.get(JOURNAL_ENV)
    return Path(path) if path else None


def _write_down(journal: Path, entries: list[dict[str, str]]) -> None:
    with journal.open("a", encoding="utf-8", errors="surrogateescape") as stream:
        # How many follow, so that a journal cut short later on is noticed.
        for entry in ({"batch": len(entries)}, *entries):
            stream.write(json.dumps(entry) + "\n")
        stream.flush()
        os.fsync(stream.fileno())


def move_all(moves: Iterable[tuple[Path, Path]]) -> list[tuple[Path, Path]]:
    """Rename each source to its destination, returning the moves that were made.

    A missing source or an occupied destination is left alone, so a second run over
    the same list only finishes what the first one did not. A move that fails raises.
    """
    wanted = [
        (source, target)
        for source, target in moves
        if source != target and source.exists() and not target.exists()
    ]
    journal = _journal()
    if journal and wanted:
        _write_down(journal, [{"from": str(s), "to": str(t)} for s, t in wanted])
    done = []
    for source, target in wanted:
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            continue
        source.rename(target)
        done.append((source, target))
    return done


def copy_all(copies: Iterable[tuple[Path, Path]]) -> None:
    """Copy each source to its destination, leaving an existing destination alone."""
    wanted = [(s, t) for s, t in copies if s.is_file() and not t.exists()]
    journal = _journal()
    if journal and wanted:
        _write_down(journal, [{"copied": str(s), "to": str(t)} for s, t in wanted])
    for source, target in wanted:
        target.parent.mkdir(parents=True, exist_ok=True)
        # Under another name until it is whole, as a file that exists is not copied again.
        partial = target.with_name(PARTIAL_NAME)
        shutil.copy2(source, partial)
        with partial.open("rb") as stream:
            os.fsync(stream.fileno())
        partial.rename(target)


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


@contextmanager
def edited(path: Path) -> Iterator[Path]:
    """A draft of `path` to change, which replaces it once it is written down.

    Outside an upgrade run the draft is the file itself.
    """
    journal = _journal()
    if journal is None:
        yield path
        return
    number = len(list(journal.parent.glob("*.old")))
    draft = journal.with_name(f"{number:06d}-{path.name}.new")
    old = draft.with_suffix(".old")
    for copy in (old, draft):
        shutil.copyfile(path, copy)
    yield draft
    for copy in (old, draft):
        with copy.open("rb") as stream:
            os.fsync(stream.fileno())
    _write_down(journal, [{"edited": str(path), "to": draft.name}])
    # Written in place, since a single bind-mounted file can't be replaced.
    path.write_bytes(draft.read_bytes())


class Kind(StrEnum):
    MOVED = "from"
    COPIED = "copied"
    EDITED = "edited"


@dataclass(frozen=True)
class Entry:
    kind: Kind
    source: Path
    target: Path


def entries(journal: Path) -> list[Entry]:
    """The changes that were written down, oldest first."""
    if not journal.exists():
        return []
    found: list[Entry] = []
    start = whole = 0
    with journal.open(encoding="utf-8", errors="surrogateescape") as stream:
        for line in stream:
            if not line.endswith("\n"):
                break
            try:
                entry = json.loads(line)
                if "batch" in entry:
                    start, whole = len(found), len(found) + entry["batch"]
                    continue
                kind = next(kind for kind in Kind if kind in entry)
                # An edit's draft is beside the journal, wherever that is now.
                target = journal.parent / entry["to"]
                found.append(Entry(kind, Path(entry[kind]), target))
            except (ValueError, KeyError, TypeError, StopIteration) as exc:
                raise ArchiveCorruptError(f"{journal} is damaged") from exc
    # A batch that was still being written had not started.
    if len(found) < whole and any(_is_done(entry) for entry in found[start:]):
        raise ArchiveCorruptError(f"{journal} has lost its end")
    return found


def _is_done(entry: Entry) -> bool:
    return entry.target.exists() and (
        entry.kind == Kind.COPIED or not entry.source.exists()
    )


def undo(journal: Path) -> list[str]:
    """Put every moved file back, newest move first, and list those in a newer one's way.

    Raises when the disk refuses, with the rest still to be done by another call.
    """
    problems = []
    for entry in reversed(entries(journal)):
        source, target = entry.source, entry.target
        if entry.kind == Kind.EDITED:
            _undo_edit(source, target)
            continue
        if entry.kind == Kind.COPIED:
            target.with_name(PARTIAL_NAME).unlink(missing_ok=True)
            # One that differs was written to since, and stays.
            if source.is_file() and target.is_file() and cmp(source, target, False):
                target.unlink()
            continue
        if not target.exists():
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
            raise BackupError(f"{target} could not go back to {source}: {exc}") from exc
    _drop_holding(journal, only_empty=True)
    return problems


def _undo_edit(path: Path, draft: Path) -> None:
    """Put the old content back, unless somebody else has changed the file since."""
    try:
        old = draft.with_suffix(".old").read_bytes()
        now = path.read_bytes() if path.exists() else b""
        if now == old:
            return
        # The start of either one is a write that was cut off.
        if draft.read_bytes().startswith(now) or old.startswith(now):
            path.write_bytes(old)
        else:
            log.warning(f"{path} was edited since, so it stays as it is")
    except OSError as exc:
        raise BackupError(f"{path} could not be put back: {exc}") from exc


def commit(journal: Path) -> None:
    """Delete for good what the migrations removed."""
    _drop_holding(journal, only_empty=False)


def _drop_holding(journal: Path, *, only_empty: bool) -> None:
    name = f"{HOLDING_PREFIX}{journal.parent.name}"
    parents = {entry.target.parent for entry in entries(journal)}
    folders = {folder for folder in parents if folder.name == name}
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
        make_private(stream.fileno(), 0o600)
        json.dump(data, stream, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)
    fsync_dir(path.parent)
