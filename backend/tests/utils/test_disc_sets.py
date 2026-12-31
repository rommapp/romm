from typing import Any

import pytest

from models.rom import RomFile, RomFileCategory
from utils.disc_sets import (
    disc_one_title_id,
    files_sharing_saves,
    loaded_file,
    moves_to_disc_one,
    save_root,
)


def _file(name: str, **columns: Any) -> RomFile:
    return RomFile(
        **{"file_name": name, "file_path": "p", "file_size_bytes": 1, **columns}
    )


def _roots(files: list[RomFile]) -> dict[str, str]:
    """Map each file's name to the name of the file its saves belong to."""
    return {f.file_name: save_root(f, files).file_name for f in files}


def _assert_every_file_roots_to(name: str, files: list[RomFile]) -> None:
    assert _roots(files) == {f.file_name: name for f in files}


@pytest.mark.parametrize(
    "names",
    [
        ["Game (Disc 1).chd", "Game (Disc 2).chd", "Game (Disc 10).chd"],
        ["Game (USA) (Disc 1) (Leon).chd", "Game (USA) (Disc 2) (Claire).chd"],
        ["Game_CD1_.chd", "Game_CD2_.chd"],
        ["game_disc1.chd", "game_disc2.chd"],
        ["Game (Disc I).chd", "Game (Disc II).chd", "Game (Disc III).chd"],
        ["Game (Disc A).chd", "Game (Disc B).chd"],
        ["Game (Disc 1).chd", "Game (Disc 2A).chd", "Game (Disc 2B).chd"],
    ],
)
def test_every_disc_saves_to_the_one_named_disc_one(names: list[str]):
    files = [_file(name) for name in reversed(names)]

    _assert_every_file_roots_to(names[0], files)


def test_the_discs_own_number_beats_its_name():
    files = [
        _file("Game (Disc 1).chd", disc_number=2),
        _file("Game (Disc 2).chd", disc_number=1),
    ]

    _assert_every_file_roots_to("Game (Disc 2).chd", files)


def test_names_decide_when_a_header_gives_no_number():
    files = [_file("Game (Disc 1).chd", disc_number=2), _file("Game (Disc 2).chd")]

    _assert_every_file_roots_to("Game (Disc 1).chd", files)


def test_a_sheet_takes_the_number_its_tracks_give():
    files = [
        _file("a.gdi"),
        _file("a (Track 1).bin"),
        _file("a (Track 3).bin", disc_number=2, disc_count=2),
        _file("b.gdi"),
        _file("b (Track 3).bin", disc_number=1, disc_count=2),
    ]

    _assert_every_file_roots_to("b.gdi", files)


@pytest.mark.parametrize("folders", [("Disc 1", "Disc 2"), ("Game CD1", "Game CD2")])
def test_a_folder_per_disc_is_numbered_by_the_folders(folders: tuple[str, str]):
    files = [
        _file(name, file_path=f"p/{folder}")
        for folder in reversed(folders)
        for name in ("disc.gdi", "track03.bin")
    ]

    assert {save_root(f, files) for f in files} == {files[2]}


def test_a_playlists_order_decides_when_nothing_numbers_the_discs():
    files = [
        _file("Alpha.chd", title_id="T-2"),
        _file("Beta.chd", title_id="T-1"),
        _file("Game.m3u", title_id="T-1", playlist_title_ids=["T-1", "T-2"]),
    ]

    _assert_every_file_roots_to("Beta.chd", files)


@pytest.mark.parametrize(
    "extensions",
    [
        ("ccd", "cue", "img", "sub"),
        ("chd", "cue", "bin"),
        ("chd", "sbi"),
        ("mds", "mdf"),
    ],
)
def test_a_disc_kept_in_several_files_is_one_disc(extensions: tuple[str, ...]):
    files = [_file(f"Game (Disc {n}).{ext}") for n in (1, 2) for ext in extensions]
    main = next((e for e in extensions if e in ("ccd", "cue", "mds")), "chd")

    roots = _roots(files)

    discs = [e for e in extensions if e not in ("sub", "sbi")]
    assert {roots[f"Game (Disc {n}).{e}"] for n in (1, 2) for e in discs} == {
        f"Game (Disc 1).{main}"
    }


def test_versions_in_their_own_folders_keep_a_disc_one_each():
    files = [
        _file(f"Game (Disc {n}).chd", file_path=f"p/{region}")
        for region in ("USA", "Japan")
        for n in (1, 2)
    ]

    assert [save_root(f, files) for f in files] == [
        files[0],
        files[0],
        files[2],
        files[2],
    ]


def test_a_second_version_of_a_later_disc_does_not_join_the_set():
    files = [
        _file("Game (Disc 1) (USA).chd"),
        _file("Game (Disc 2) (USA).chd"),
        _file("Game (Disc 2) (Japan).chd"),
    ]

    assert [save_root(f, files) for f in files] == [files[0], files[0], files[2]]


def test_discs_in_unrelated_folders_are_no_set():
    files = [
        _file("Game (Disc 1).chd", file_path="p/USA"),
        _file("Game (Disc 2).chd", file_path="p/Japan"),
    ]

    assert [save_root(f, files) for f in files] == files


def test_a_cover_beside_a_disc_does_not_hide_its_folders_number():
    files = [
        _file(name, file_path=f"p/Disc {n}")
        for n in (1, 2)
        for name in ("game.chd", "cover.jpg")
    ]

    assert save_root(files[2], files) is files[0]


def test_a_later_discs_track_is_not_disc_ones():
    files = [
        _file("game1.cue"),
        _file("game1.bin", disc_number=2, disc_count=2),
        _file("game10.cue"),
        _file("game10.bin", disc_number=1, disc_count=2),
    ]

    _assert_every_file_roots_to("game10.cue", files)


@pytest.mark.parametrize(
    "files",
    [
        [_file("Game (USA).chd"), _file("Game (Japan).chd")],
        [_file("Game (USA).rvz", disc_number=1), _file("Game (EU).rvz", disc_number=1)],
        [
            _file("Game (USA).chd", title_id="SLUS-00892"),
            _file("Game (Europe).chd", title_id="SLES-02080"),
        ],
        [
            _file("Game.chd", title_id="SLUS-00892"),
            _file("Game (Hack).chd", title_id="SLUS-00892"),
        ],
        [
            _file("Game (France).chd", title_id="SLES-02081"),
            _file("Game (Germany).chd", title_id="SLES-02082"),
        ],
        [_file("Game (USA) (Disc 1).chd"), _file("Game (Japan) (Disc 2).chd")],
        [
            _file("Game (USA) (Disc 1).chd", disc_number=1, disc_count=2),
            _file("Game (Japan) (Disc 2).chd", disc_number=2, disc_count=2),
        ],
        [_file("Game (Disc 1) (USA).chd"), _file("Game (Disc 2) (Japan).chd")],
        [_file("Game (USA).rvz", disc_number=1), _file("Game (EU).rvz", disc_number=2)],
        [
            _file("Alpha.gdi", disc_number=1, disc_count=1),
            _file("Beta.gdi", disc_number=2, disc_count=3),
        ],
        [_file("Game (Disc 2).chd"), _file("Game (Disc 3).chd")],
        [_file("Game.chd"), _file("Game (Disc 2).chd")],
    ],
    ids=[
        "regions",
        "numbered 1 twice",
        "serials",
        "one serial",
        "serials of one region",
        "two regions' discs",
        "two regions' numbered discs",
        "regions after the disc tag",
        "numbers without a total",
        "different totals",
        "no disc 1",
        "partly",
    ],
)
def test_files_that_are_no_set_keep_their_own_saves(files: list[RomFile]):
    assert _roots(files) == {f.file_name: f.file_name for f in files}


def test_two_regions_of_a_set_keep_a_disc_one_each():
    files = [
        _file(f"Game ({region}) (Disc {n}).chd")
        for region in ("USA", "Japan")
        for n in (1, 2)
    ]

    assert _roots(files) == {
        f"Game ({region}) (Disc {n}).chd": f"Game ({region}) (Disc 1).chd"
        for region in ("USA", "Japan")
        for n in (1, 2)
    }


def test_a_later_disc_of_another_region_does_not_join_the_set():
    files = [
        _file("Game (USA) (Disc 1).chd"),
        _file("Game (USA) (Disc 2).chd"),
        _file("Game (Japan) (Disc 2).chd"),
    ]

    assert _roots(files) == {
        "Game (USA) (Disc 1).chd": "Game (USA) (Disc 1).chd",
        "Game (USA) (Disc 2).chd": "Game (USA) (Disc 1).chd",
        "Game (Japan) (Disc 2).chd": "Game (Japan) (Disc 2).chd",
    }


def test_each_playlist_saves_to_its_own_sets_disc_one():
    files = [
        _file("Game (USA).m3u"),
        _file("Game (Japan).m3u"),
        _file("Game (Japan) (Disc 1).chd"),
        _file("Game (Japan) (Disc 2).chd"),
        _file("Game (USA) (Disc 1).chd"),
        _file("Game (USA) (Disc 2).chd"),
    ]

    assert save_root(files[0], files).file_name == "Game (USA) (Disc 1).chd"
    assert save_root(files[1], files).file_name == "Game (Japan) (Disc 1).chd"


@pytest.mark.parametrize(
    ("playlists", "loaded"),
    [
        (["Game.m3u"], "Game.m3u"),
        ([], "Game (Disc 1).chd"),
        (["Game.m3u", "Game (Alt).m3u"], "Game (Disc 1).chd"),
    ],
    ids=["one playlist", "none", "two"],
)
def test_an_emulator_loads_the_sets_only_playlist(playlists: list[str], loaded: str):
    discs = [_file("Game (Disc 1).chd"), _file("Game (Disc 2).chd")]
    files = [*discs, *(_file(name) for name in playlists)]

    assert [loaded_file(disc, files).file_name for disc in discs] == [loaded] * 2


def test_another_sets_playlist_is_not_loaded():
    files = [
        _file("Game (USA).m3u"),
        *(
            _file(f"Game ({r}) (Disc {n}).chd")
            for r in ("USA", "Japan")
            for n in (1, 2)
        ),
    ]

    assert loaded_file(files[1], files) is files[0]
    assert loaded_file(files[4], files) is files[3]


@pytest.mark.parametrize(
    "extra", ["Game (Bonus Disc).chd", "Game (Cover).jpg", "Game (Disc 1).dvd"]
)
def test_what_comes_with_the_only_set_saves_to_its_disc_one(extra: str):
    files = [
        _file("Game.m3u"),
        _file(extra),
        _file("Game (Disc 1).chd"),
        _file("Game (Disc 2).chd"),
    ]

    _assert_every_file_roots_to("Game (Disc 1).chd", files)


@pytest.mark.parametrize("extra", ["Fix.aps", "Fix.rup", "Cover.avif", "Notes.txt"])
def test_a_side_file_does_not_count_as_a_disc_of_the_set(extra: str):
    files = [
        _file("Alpha.gdi", disc_number=2, disc_count=2),
        _file("Beta.gdi", disc_number=1, disc_count=2),
        _file(extra),
    ]

    _assert_every_file_roots_to("Beta.gdi", files)


def test_side_files_beside_two_sets_keep_their_own_saves():
    files = [
        _file("cover.jpg"),
        _file("Game (Europe) (Bonus Disc).chd"),
        *(
            _file(f"Game ({r}) (Disc {n}).chd")
            for r in ("USA", "Japan")
            for n in (1, 2)
        ),
    ]

    assert save_root(files[0], files) is files[0]
    assert save_root(files[1], files) is files[1]


def test_what_is_named_after_another_version_stays_with_it():
    files = [
        _file("Game (Europe).chd"),
        _file("Game (Europe).sbi"),
        _file("Game (Europe) (Bonus Disc).chd"),
        _file("Game (USA) (Disc 1).chd"),
        _file("Game (USA) (Disc 2).chd"),
    ]

    assert [save_root(f, files) for f in files[:3]] == files[:3]


def test_a_hacked_later_disc_does_not_join_a_full_set():
    files = [
        _file("Game (Disc 1) (Leon).chd"),
        _file("Game (Disc 2) (Claire).chd"),
        _file("Game (Disc 2) (Hack).chd"),
    ]

    assert [save_root(f, files) for f in files] == files


def test_names_decide_when_headers_disagree_on_the_total():
    files = [
        _file("Game (Disc 1).gdi", disc_number=2, disc_count=3),
        _file("Game (Disc 2).gdi", disc_number=1, disc_count=1),
    ]

    _assert_every_file_roots_to("Game (Disc 1).gdi", files)


def test_disc_ones_other_format_is_no_move():
    files = [_file(f"Game (Disc {n}).{ext}") for n in (1, 2) for ext in ("chd", "iso")]

    assert moves_to_disc_one(files) == [(files[2], files[0]), (files[3], files[0])]


def test_a_playlist_that_could_be_for_either_set_keeps_its_saves():
    files = [
        _file("Game.m3u"),
        *(
            _file(f"Game ({r}) (Disc {n}).chd")
            for r in ("USA", "Japan")
            for n in (1, 2)
        ),
    ]

    assert save_root(files[0], files) is files[0]
    files[0].playlist_title_ids = ["T-1", "T-2"]
    files[3].title_id, files[4].title_id = "T-1", "T-2"
    assert save_root(files[0], files) is files[3]


def test_a_playlist_alone_keeps_its_saves():
    files = [_file("Game.m3u")]

    assert save_root(files[0], files) is files[0]


@pytest.mark.parametrize(
    "columns", [{"category": RomFileCategory.DLC}, {"missing_from_fs": True}]
)
def test_only_game_files_on_disk_are_discs(columns: dict[str, Any]):
    files = [_file("Game (Disc 1).chd", **columns), _file("Game (Disc 2).chd")]

    assert _roots(files) == {f.file_name: f.file_name for f in files}


def test_the_files_sharing_saves_are_the_whole_set():
    files = [
        _file("Game (Disc 1).chd"),
        _file("Game (Disc 2).chd"),
        _file("Game.m3u"),
        _file("Bonus.chd", category=RomFileCategory.DLC),
    ]

    assert files_sharing_saves(files[1], files) == files[:3]
    assert files_sharing_saves(files[3], files) == [files[3]]


def test_disc_ones_title_id_names_the_set():
    files = [
        _file("Game (Disc 1).chd", title_id="T-2", disc_number=2),
        _file("Game (Disc 2).chd", title_id="T-1", disc_number=1),
    ]

    assert disc_one_title_id("T-2", files) == "T-1"
    assert disc_one_title_id("T-9", files) is None
