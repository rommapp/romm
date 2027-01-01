"""Which file of a multi-disc game its saves belong to."""

import re
from collections import Counter, defaultdict
from collections.abc import Callable, Hashable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Final

from sqlalchemy import ColumnElement, or_

from models.rom import RomFile
from utils.m3u import (
    BASE_GAME_CATEGORIES,
    COMPANION_EXTENSIONS,
    DESCRIPTOR_EXTENSIONS,
    DISC_TAG_REGEX,
    disc_number_in,
    is_playlist,
)
from utils.media_types import ALLOWED_IMAGE_EXTENSIONS
from utils.rom_patcher import SUPPORTED_PATCH_EXTENSIONS

# The file an emulator loads from a multi-file disc set, ahead of its tracks.
LOADER_EXTENSIONS: Final = DESCRIPTOR_EXTENSIONS | {"toc"}
# Files kept beside a disc that are neither a disc nor one of its tracks.
_SIDE_FILE_EXTENSIONS: Final = frozenset(
    {
        *("sbi", "lsd", "sub", "dvd", "cht", "srm", "sav", "bak"),
        *(
            extension.removeprefix(".")
            for extension in SUPPORTED_PATCH_EXTENSIONS | ALLOWED_IMAGE_EXTENSIONS
        ),
        *("pdf", "txt", "nfo", "xml", "json", "dat", "url"),
        *("md5", "sfv", "sha1", "sha256"),
    }
)

# "(Bonus Disc)", an unnumbered disc that comes with the game.
_EXTRA_DISC_TAG: Final = re.compile(
    r"\((?:bonus|extras?|special|making of)[^()]*\b(?:disc|disk|cd|dvd)\)", re.I
)
_REGION: Final = re.compile(
    r"\b(?:usa|europe|japan|world|asia|korea|china|taiwan|australia|brazil|canada"
    r"|france|germany|italy|spain|uk|netherlands|sweden|russia)\b",
    re.I,
)

# "_CD1_", "disc2" and "(Disc II)", too loose to trust unless a whole set agrees.
_LOOSE_DISC_TAG: Final = re.compile(
    r"(?<![a-z0-9])(?:disc|disk|cd|disque)[\s_.-]*(?:([0-9]{1,2})|([ivx]{1,4}))(?![a-z0-9])",
    re.I,
)
# Every disc tag, strict or loose, holds one of these.
_DISC_WORDS: Final = ("disc", "disk", "cd", "disque")
_ROMAN: Final = {
    numeral: number
    for number, numeral in enumerate(
        ("i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x"), start=1
    )
}

FilePath = tuple[str, str]


def _path(file: RomFile) -> FilePath:
    return file.file_path, file.file_name


def _extension(file: RomFile) -> str:
    return file.file_name.rpartition(".")[2].lower()


def _stem(file: RomFile) -> str:
    return file.file_name.rpartition(".")[0].casefold() or file.file_name.casefold()


def _loose_number_in(name: str) -> int | None:
    match = _LOOSE_DISC_TAG.search(name)
    if not match:
        return None
    number, numeral = match.groups()
    return int(number) if number else _ROMAN.get(numeral.lower())


def _around_tag(name: str) -> tuple[str, str] | None:
    """The name before and after its disc tag, or None without one."""
    match = DISC_TAG_REGEX.search(name) or _LOOSE_DISC_TAG.search(name)
    if not match:
        return None
    return _trimmed(name[: match.start()]), name[match.end() :].lstrip(" )]_-.")


def _trimmed(prefix: str) -> str:
    """The name without the separator that leads into a disc tag."""
    return prefix.rstrip(" ([_-.")


@dataclass(eq=False)
class _Disc:
    """One disc: its files in every format, and their tracks."""

    folder: str
    stem: str
    files: list[RomFile] = field(default_factory=list)
    tracks: list[RomFile] = field(default_factory=list)

    @property
    def main_file(self) -> RomFile:
        """The sheet an emulator loads, or else the first file by name."""
        return next(
            (f for f in self.files if _extension(f) in LOADER_EXTENSIONS), self.files[0]
        )

    @property
    def header_number(self) -> int | None:
        """The number the disc's header gives, which a scan stores on a sheet's tracks."""
        numbers = {f.disc_number for f in (*self.files, *self.tracks) if f.disc_number}
        return numbers.pop() if len(numbers) == 1 else None

    @property
    def header_count(self) -> int | None:
        """How many discs the disc's header says its set has."""
        counts = {f.disc_count for f in (*self.files, *self.tracks) if f.disc_count}
        return counts.pop() if len(counts) == 1 else None

    @property
    def title_id(self) -> str | None:
        """The disc's title id, which a scan stores on a sheet's tracks."""
        ids = {f.title_id for f in (*self.files, *self.tracks) if f.title_id}
        return ids.pop() if len(ids) == 1 else None

    @property
    def parent_folder(self) -> str:
        return self.folder.rpartition("/")[0]

    @property
    def folder_name(self) -> str:
        return self.folder.rpartition("/")[2].casefold()


def _first_numbered(
    discs: Sequence[_Disc],
    name_of: Callable[[_Disc], str],
    *,
    may_repeat: bool = False,
) -> _Disc | None:
    """Disc 1, by the first source that numbers every disc and calls just one of them 1.

    Args:
        name_of: the name that can carry a disc tag.
        may_repeat: whether two discs can share a later number, as "(Disc 2A)" and
            "(Disc 2B)" do. Elsewhere a repeat means two versions of the game.
    """
    # Discs whose headers give different totals are of different games.
    is_one_total = len({d.header_count for d in discs} - {None}) <= 1
    numberings: tuple[Callable[[_Disc], int | None], ...] = (
        lambda d: d.header_number if is_one_total else None,
        lambda d: disc_number_in(name_of(d)),
        lambda d: _loose_number_in(name_of(d)),
    )
    for number_of in numberings:
        numbers = [number_of(disc) for disc in discs]
        if None in numbers or numbers.count(1) != 1:
            continue
        if may_repeat or len(set(numbers)) == len(numbers):
            return discs[numbers.index(1)]
    return None


def _grouped(
    discs: Iterable[_Disc], key_of: Callable[[_Disc], Hashable | None]
) -> list[list[_Disc]]:
    """The discs sharing a key, in groups of two or more, leaving out any whose key is None."""
    groups: dict[Hashable, list[_Disc]] = defaultdict(list)
    for disc in discs:
        if (key := key_of(disc)) is not None:
            groups[key].append(disc)
    return [group for group in groups.values() if len(group) > 1]


def _title_and_regions(
    disc: _Disc, tag: tuple[str, str] | None
) -> tuple[str, frozenset[str]]:
    """The name before the disc tag, and the regions named after it."""
    title, rest = tag or (_trimmed(disc.stem), "")
    return title, frozenset(_REGION.findall(rest))


class _DiscSets:
    def __init__(self, files: Iterable[RomFile]) -> None:
        games = sorted(
            (
                f
                for f in files
                if f.category in BASE_GAME_CATEGORIES and not f.missing_from_fs
            ),
            key=lambda f: (f.file_name.lower(), f.file_path or ""),
        )
        self.playlists = [f for f in games if is_playlist(f)]
        side_files: list[RomFile] = []
        sheet_folders = {
            f.file_path for f in games if _extension(f) in LOADER_EXTENSIONS
        }
        by_name: dict[FilePath, _Disc] = {}
        sheets_in: dict[str, dict[str, _Disc]] = defaultdict(dict)
        tracks: list[RomFile] = []
        for file in games:
            extension = _extension(file)
            if file.file_path in sheet_folders and extension in COMPANION_EXTENSIONS:
                tracks.append(file)
            elif extension in _SIDE_FILE_EXTENSIONS:
                side_files.append(file)
            elif not is_playlist(file):
                folder, stem = file.file_path or "", _stem(file)
                disc = by_name.setdefault((folder, stem), _Disc(folder, stem))
                disc.files.append(file)
                if extension in LOADER_EXTENSIONS:
                    sheets_in[folder][stem] = disc
        for track in tracks:
            if owner := self._owner(track, sheets_in[track.file_path or ""]):
                owner.tracks.append(track)
        self.discs = list(by_name.values())
        # Each side file, with the disc it is named after when there is one.
        self.side_files = [
            (file, by_name.get((file.file_path or "", _stem(file))))
            for file in side_files
        ]

    @staticmethod
    def _owner(track: RomFile, sheets: dict[str, _Disc]) -> _Disc | None:
        """The disc whose sheet the track is named after, or else that of the only sheet."""
        stem = _stem(track)
        named = next(
            (sheets[stem[:n]] for n in range(len(stem), 0, -1) if stem[:n] in sheets),
            None,
        )
        return named or (next(iter(sheets.values())) if len(sheets) == 1 else None)

    def _listed_first(self, discs: Sequence[_Disc]) -> _Disc | None:
        """The disc a playlist lists first, when it lists every one by a different id."""
        by_id = {disc.title_id: disc for disc in discs}
        if len(by_id) != len(discs) or None in by_id:
            return None
        return next(
            (
                by_id[listed[0]]
                for playlist in self.playlists
                if (listed := playlist.playlist_title_ids) and set(listed) == set(by_id)
            ),
            None,
        )

    def _sets(self) -> Iterable[tuple[Sequence[_Disc], _Disc]]:
        """Each group of discs that something numbers as one set, with its disc 1.

        Narrowest first, so two versions of a game kept together stay apart.
        """

        def name(disc: _Disc) -> str:
            return disc.stem

        tags = {d: _around_tag(d.stem) for d in self.discs}
        for discs in _grouped(
            self.discs, lambda d: (d.folder, tag) if (tag := tags[d]) else None
        ):
            if first := _first_numbered(discs, name, may_repeat=True):
                yield discs, first
        for discs in _grouped(
            self.discs, lambda d: (d.folder, *_title_and_regions(d, tags[d]))
        ):
            if first := _first_numbered(discs, name):
                yield discs, first
        # Names without a tag give no number, so only the headers or a playlist can.
        for discs in _grouped(
            self.discs, lambda d: d.folder if tags[d] is None else None
        ):
            is_whole_set = all(d.header_count == len(discs) for d in discs)
            first = _first_numbered(discs, name) if is_whole_set else None
            if first := first or self._listed_first(discs):
                yield discs, first
        # A folder per disc, such as "Disc 1/game.cue" and "Disc 2/game.cue".
        discs_in = Counter(d.folder for d in self.discs)
        for discs in _grouped(
            (d for d in self.discs if discs_in[d.folder] == 1),
            lambda d: (
                (d.parent_folder, tag) if (tag := _around_tag(d.folder_name)) else None
            ),
        ):
            if first := _first_numbered(discs, lambda d: d.folder_name):
                yield discs, first

    def roots(self) -> dict[FilePath, _Disc]:
        """Disc 1 for each file of a set, by path."""
        by_disc: dict[_Disc, _Disc] = {}
        for discs, first in self._sets():
            for disc in discs:
                by_disc.setdefault(disc, first)
        self._add_extra_discs(by_disc)
        roots = {
            _path(file): first
            for disc, first in by_disc.items()
            for file in (*disc.files, *disc.tracks)
        }
        for playlist in self.playlists:
            if disc_one := self._disc_one_of(playlist, by_disc):
                roots[_path(playlist)] = disc_one
        # A file named after no disc, such as a cover, goes with the only set.
        firsts = set(by_disc.values())
        only = firsts.pop() if len(firsts) == 1 else None
        for file, owner in self.side_files:
            if disc_one := (by_disc.get(owner) if owner else only):
                roots[_path(file)] = disc_one
        return roots

    def _add_extra_discs(self, by_disc: dict[_Disc, _Disc]) -> None:
        """Give each "(Bonus Disc)" the disc 1 of the one set it is named after."""
        firsts = set(by_disc.values())
        for disc in self.discs:
            match = _EXTRA_DISC_TAG.search(disc.stem)
            if match is None or disc in by_disc:
                continue
            title = _trimmed(disc.stem[: match.start()])
            named_alike = [
                first
                for first in firsts
                if first.folder == disc.folder
                and (_around_tag(first.stem) or ("",))[0] == title
            ]
            if len(named_alike) == 1:
                by_disc[disc] = named_alike[0]

    def _disc_one_of(
        self, playlist: RomFile, by_disc: dict[_Disc, _Disc]
    ) -> _Disc | None:
        """Disc 1 of the discs a playlist lists, by their ids or else its name.

        None when they point to more than one disc 1.
        """
        ids = set(playlist.playlist_title_ids or ())
        stem = _stem(playlist)
        listed = (
            [d for d in self.discs if d.title_id in ids]
            or [d for d in self.discs if d.stem.startswith(stem)]
            or self.discs
        )
        candidates = {by_disc[d] for d in listed if d in by_disc} or set(listed)
        return candidates.pop() if len(candidates) == 1 else None


def may_mark_a_set() -> ColumnElement[bool]:
    """Matches, in SQL, the files that can number a set's discs. A ROM without one
    holds no set, so its files need no reading."""
    return or_(
        RomFile.disc_number.is_not(None),
        RomFile.file_name.ilike("%.m3u"),
        *(
            column.ilike(f"%{word}%")
            for column in (RomFile.file_name, RomFile.file_path)
            for word in _DISC_WORDS
        ),
    )


def save_roots(files: Iterable[RomFile]) -> dict[FilePath, RomFile]:
    """Map each file of a multi-disc set, by folder and name, to the disc 1 file that
    holds its saves."""
    return {path: disc.main_file for path, disc in _DiscSets(files).roots().items()}


def moves_to_disc_one(files: Iterable[RomFile]) -> list[tuple[RomFile, RomFile]]:
    """Each file of a set that isn't part of disc 1, with disc 1's file.

    Disc 1's other formats are left out, since saves keyed to one are on disc 1 already.
    """
    files = list(files)
    roots = _DiscSets(files).roots()
    return [
        (file, first.main_file)
        for file in files
        if (first := roots.get(_path(file)))
        and file not in (*first.files, *first.tracks)
    ]


def save_root(file: RomFile, files: Iterable[RomFile]) -> RomFile:
    """The file `file`'s saves belong to: disc 1 of its set, or else itself.

    Args:
        files: every file of the ROM.
    """
    return save_roots(files).get(_path(file), file)


def loaded_file(file: RomFile, files: Sequence[RomFile]) -> RomFile:
    """The file an emulator loads to play `file`'s game, which it names saves after:
    the library's playlist for the set when it has exactly one, or else disc 1.

    Args:
        files: every file of the ROM.
    """
    roots = save_roots(files)
    root = roots.get(_path(file), file)
    playlists = [
        f
        for f in files
        if is_playlist(f)
        and (listed := roots.get(_path(f)))
        and _path(listed) == _path(root)
    ]
    return playlists[0] if len(playlists) == 1 else root


def disc_one_title_id(title_id: str, files: Sequence[RomFile]) -> str | None:
    """The title id of disc 1 in the set holding `title_id`'s file, or None without a set."""
    holder = next((f for f in files if f.title_id == title_id), None)
    root = _DiscSets(files).roots().get(_path(holder)) if holder else None
    return root.title_id if root else None


def files_sharing_saves(file: RomFile, files: Sequence[RomFile]) -> list[RomFile]:
    """The files whose saves belong with `file`'s, `file` included."""
    roots = save_roots(files)
    root = _path(roots.get(_path(file), file))
    sharing = [f for f in files if _path(roots.get(_path(f), f)) == root]
    return sharing or [file]
