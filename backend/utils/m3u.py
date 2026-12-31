from __future__ import annotations

import os
import re
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING

from models.rom import RomFileCategory
from utils.rom_patcher import is_patch_file_name

if TYPE_CHECKING:
    from models.rom import RomFile

# Files that ride along with a game but never boot as a disc.
NON_DISC_CATEGORIES = frozenset(
    {
        RomFileCategory.MANUAL,
        RomFileCategory.WALKTHROUGH,
        RomFileCategory.SCREENSHOT,
        RomFileCategory.SOUNDTRACK,
        RomFileCategory.CHEAT,
        RomFileCategory.PATCH,
    }
)

# Files outside any category folder carry no category.
BASE_GAME_CATEGORIES = frozenset({None, RomFileCategory.GAME})

# Sheet formats that describe a disc by pointing at raw track files: .cue for
# BIN/CUE, .gdi for Dreamcast, .ccd for CloneCD and .mds for Alcohol. No one
# format is privileged over the others. Mirrored in frontend/src/app/utils/playerDisc.ts.
DESCRIPTOR_EXTENSIONS = frozenset({"cue", "gdi", "ccd", "mds"})

# The raw tracks those sheets point at, data and CDDA audio alike. None of them
# is loadable on its own, so a sheet in the set means its tracks are data rather
# than discs -- but only those tracks. Anything else present stays a disc in its
# own right. Kept in step with the shell's own list in src/main/discs/m3u.ts
# and with frontend/src/app/utils/playerDisc.ts.
COMPANION_EXTENSIONS = frozenset(
    {"bin", "raw", "img", "sub", "mdf", "wav", "ogg", "flac", "mp3"}
)


# "(Disc 2)", "(CD 2)", TOSEC's "(Disk 1 of 2)", split "(Disc 2A)", lettered
# "(Disc B)". A letter needs a space, so "(CDi)" isn't disc 9. Mirrored in
# frontend/src/app/utils/playerDisc.ts.
DISC_TAG_REGEX = re.compile(
    r"\((?:disc|disk|cd|disque)(?:\s*([0-9]+)[a-z]?|\s+((?a:[a-z])))"
    r"(?:\s+of\s+[0-9]+)?\)",
    re.I,
)


def disc_number(file: RomFile) -> int | None:
    """The disc a file's name claims to be (A counts as 1), or None."""
    return disc_number_in(file.file_name)


def disc_number_in(name: str) -> int | None:
    """The number in a name's disc tag (A counts as 1), or None."""
    match = DISC_TAG_REGEX.search(name)
    if not match:
        return None
    number, letter = match.groups()
    return int(number) if number else ord(letter.lower()) - ord("a") + 1


def _disc_order(file: RomFile) -> tuple[bool, int, str]:
    """Sort numbered discs first and in order, then the rest by name."""
    number = disc_number(file)
    return (number is None, number or 0, file.file_name)


# Far above any real playlist, whose lines are a few disc names.
_MAX_PLAYLIST_CHARS = 1024 * 1024


def _playlist_entries(m3u_path: Path) -> list[list[Path]] | None:
    """Each disc line's possible paths, literal first since a POSIX name may
    hold the backslashes Windows playlists separate folders with."""
    try:
        with m3u_path.open(encoding="utf-8-sig", errors="replace") as playlist:
            lines = playlist.read(_MAX_PLAYLIST_CHARS).splitlines()
    except OSError:
        return None
    entries = []
    for line in dict.fromkeys(lines):
        entry = line.strip()
        if not entry or entry.startswith("#"):
            continue
        candidates = [entry]
        if "\\" in entry:
            candidates.append(entry.replace("\\", "/"))
        entries.append(
            [
                path if path.is_absolute() else m3u_path.parent / path
                for path in map(Path, candidates)
            ]
        )
    return entries


def first_playlist_entry(m3u_path: Path) -> Path | None:
    """Resolve an .m3u playlist to the first disc file it lists.

    Returns:
        The first entry's path, or None when the playlist can't be read or that
        entry isn't a file on disk.
    """
    entries = _playlist_entries(m3u_path)
    if not entries:
        return None
    return next((path for path in entries[0] if path.is_file()), None)


def playlist_discs(m3u_path: Path) -> list[Path]:
    """Every disc file a playlist lists, in its order, skipping entries not on disk."""
    return [
        disc
        for candidates in _playlist_entries(m3u_path) or []
        if (disc := next((path for path in candidates if path.is_file()), None))
    ]


def _path_key(path: Path) -> str:
    # Only the folders resolve: promotion moves a symlinked disc, not its target.
    return os.path.normcase(str(path.parent.resolve() / path.name)).casefold()


def _same_entry(a: Path, b: Path) -> bool:
    """Whether two paths name one directory entry, so a hardlink is another."""
    try:
        if not os.path.samestat(os.stat(a.parent), os.stat(b.parent)):
            return False
        if a.name == b.name:
            return True
        # A case-insensitive filesystem spells one entry several ways.
        return a.name.casefold() == b.name.casefold() and os.path.samestat(
            os.lstat(a), os.lstat(b)
        )
    except OSError:
        return False


# Linux's own limit on symlinks followed while resolving a path.
_MAX_LINK_HOPS = 40


def _leads_to(entry: Path, disc: Path) -> bool:
    """Whether entry is disc, or a symlink chain that passes through it."""
    for _ in range(_MAX_LINK_HOPS):
        if _same_entry(entry, disc):
            return True
        try:
            entry = entry.parent / os.readlink(entry)
        except OSError:
            return False
    return False


def listing_playlist(disc: Path) -> str | None:
    """The name of an .m3u beside a lone disc that lists it, or None."""
    # An entry missing as spelled is matched ignoring case, since Windows-authored
    # playlists often differ in case from the files.
    target = _path_key(disc)
    try:
        playlists = [
            entry
            for entry in disc.parent.iterdir()
            if entry.suffix.lower() == ".m3u" and entry.is_file()
        ]
    except OSError:
        return None
    for playlist in playlists:
        for candidates in _playlist_entries(playlist) or []:
            # The path an emulator would open, as first_playlist_entry picks it.
            on_disk = next((path for path in candidates if path.is_file()), None)
            if on_disk:
                if _leads_to(on_disk, disc):
                    return playlist.name
            elif any(_path_key(path) == target for path in candidates):
                return playlist.name
    return None


def is_playlist(file: RomFile) -> bool:
    """Whether the file is an .m3u playlist."""
    return file.file_extension.lower() == "m3u"


def has_playlist(files: Iterable[RomFile]) -> bool:
    """Whether any of the files is an .m3u playlist."""
    return any(is_playlist(f) for f in files)


def _never_a_disc(file: RomFile) -> bool:
    return (
        is_playlist(file)
        or file.category in NON_DISC_CATEGORIES
        or is_patch_file_name(file.file_name)
    )


def disc_files(files: list[RomFile]) -> list[RomFile]:
    """The files of a multi-file ROM that boot as a disc, variants included.

    Where a descriptor is present the raw tracks it references are not discs,
    since they are not loadable alone. A set need not be all one format, so a
    disc that stands on its own (a .chd beside a .gdi) is kept. The playlist, the download endpoint and the disc swapper all share
    this rule.
    """
    discs = [f for f in files if not _never_a_disc(f)]
    if any(f.file_extension.lower() in DESCRIPTOR_EXTENSIONS for f in discs):
        discs = [
            f for f in discs if f.file_extension.lower() not in COMPANION_EXTENSIONS
        ]
    return sorted(discs, key=_disc_order)


def playlist_set(files: list[RomFile]) -> list[RomFile]:
    """The files a playlist covers: the base game's, or all of them when it has no disc."""
    base = [f for f in files if f.category in BASE_GAME_CATEGORIES]
    return base if disc_files(base) else files


def playlist_files(files: list[RomFile]) -> list[RomFile]:
    """The discs a playlist lists, leaving out translated, hacked and other variants."""
    return disc_files(playlist_set(files))


def needs_generated_playlist(files: list[RomFile]) -> bool:
    """Whether a download of these files should carry a generated .m3u."""
    covered = playlist_set(files)
    return bool(disc_files(covered)) and not has_playlist(covered)


def generate_m3u_content(
    files: list[RomFile],
    hidden_folder: bool,
) -> bytes:
    """Generate M3U playlist content for multi-file ROMs."""
    return "\n".join(
        f.file_name_for_download(hidden_folder) for f in playlist_files(files)
    ).encode()
