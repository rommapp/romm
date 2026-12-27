import copy
from typing import Any

import pytest
from tools.upgrade_matrix.compare import Comparison
from tools.upgrade_matrix.fixtures import database_name
from tools.upgrade_matrix.matrix import Cell, _explain, table
from tools.upgrade_matrix.proc import summary
from tools.upgrade_matrix.snapshot import INVALID_JSON, Snapshot

ROM = {"platform_id": 1, "fs_path": "roms/n64", "url_cover": ""}


def library() -> Snapshot:
    """Two entries of one file (1 and 2), and a third rom of its own."""
    return Snapshot(
        tables={
            "roms": {
                (1,): ROM | {"id": 1, "fs_name": "Game.zip"},
                (2,): ROM | {"id": 2, "fs_name": "Game.zip"},
                (3,): ROM | {"id": 3, "fs_name": "game.zip"},
            },
            "saves": {
                (1,): {"id": 1, "rom_id": 1, "user_id": 1, "file_path": "a"},
                (2,): {"id": 2, "rom_id": 2, "user_id": 1, "file_path": "b"},
            },
            "collections_roms": {
                (1, 1): {"collection_id": 1, "rom_id": 1},
                (1, 2): {"collection_id": 1, "rom_id": 2},
            },
        },
        files={("saves", (1,), "file"): "one", ("saves", (2,), "file"): "two"},
    )


def kinds(before: Snapshot, after: Snapshot) -> list[str]:
    return [problem["kind"] for problem in Comparison(before, after).run().problems]


@pytest.fixture
def after() -> Snapshot:
    return copy.deepcopy(library())


def merge_second_rom(after: Snapshot) -> None:
    del after.tables["roms"][2,]
    del after.tables["collections_roms"][1, 2]
    after.tables["saves"][2,]["rom_id"] = 1


def test_an_unchanged_library_has_no_problems(after: Snapshot):
    assert kinds(library(), after) == []


def test_a_merged_duplicate_may_only_drop_what_the_kept_rom_has(after: Snapshot):
    merge_second_rom(after)
    assert kinds(library(), after) == []


def test_a_save_lost_with_a_merged_duplicate_is_a_problem(after: Snapshot):
    merge_second_rom(after)
    del after.tables["saves"][2,]
    assert kinds(library(), after) == [
        "saves: rows lost (belonged to a merged duplicate rom)"
    ]


def test_a_rom_differing_in_case_is_not_a_duplicate(after: Snapshot):
    del after.tables["roms"][3,]
    assert kinds(library(), after) == ["roms: rows lost"]


@pytest.mark.parametrize(
    ("digest", "problem"),
    [
        (None, "saves.file: points at no file any more"),
        ("one", "saves.file: points at another file's content"),
    ],
)
def test_a_moved_save_must_keep_its_content(
    after: Snapshot, digest: str | None, problem: str
):
    after.tables["saves"][2,]["file_path"] = "moved"
    after.files["saves", (2,), "file"] = digest
    assert kinds(library(), after) == [problem]


def test_only_named_changes_are_allowed(after: Snapshot):
    before = library()
    before.tables["roms"][1,]["url_cover"] = "https://x/t_thumb/1.jpg"
    after.tables["roms"][1,]["url_cover"] = "https://x/t_1080p/1.jpg"
    assert kinds(before, after) == []
    after.tables["roms"][1,]["url_cover"] = "https://x/other.jpg"
    assert kinds(before, after) == ["roms.url_cover: changed"]


def test_explain_names_the_last_step_and_error():
    cell = Cell("4.0.0", "mysql", "mysql", "mysql-8.0")
    _explain(
        cell,
        "INFO Running upgrade 0045_a -> 0046_b\n"
        "INFO Running upgrade 0046_b -> 0047_c, more\n"
        "sqlalchemy.exc.DataError: (x) 1406 too long\n[SQL: ALTER TABLE roms]\n",
    )
    assert cell.failing_revision == "0047_c"
    assert cell.error == "sqlalchemy.exc.DataError: (x) 1406 too long"
    assert cell.failing_sql == "[SQL: ALTER TABLE roms]"


def test_explain_reads_errors_from_romm_log_lines():
    cell = Cell("4.0.0", "mysql", "mysql", "mysql-8.0")
    red, end = "\x1b[91m", "\x1b[0m"
    _explain(
        cell,
        f"{red}ERROR{end}:\t  [RomM]{red}[check]{end}[2026-01-01 00:00:00] "
        f"{end}DataError: Rom can't be read\n",
    )
    assert cell.error == "DataError: Rom can't be read"


def test_damage_from_an_old_release_may_be_repaired_but_not_made(after: Snapshot):
    broken = f"{INVALID_JSON} 1[1]1"
    before = library()
    before.tables["roms"][1,]["path_screenshots"] = broken
    after.tables["roms"][1,]["path_screenshots"] = []
    assert kinds(before, after) == []
    assert kinds(after, before) == ["roms.path_screenshots: no longer JSON"]


def test_table_orders_releases_by_version():
    def cell(release: str, status: str, **extra: Any) -> dict[str, Any]:
        base = {"variant": "mysql", "server": "mysql-8.0", "problems": [{}]}
        return base | {"release": release, "status": status} | extra

    rows = table(
        [
            cell("4.10.0", "pass"),
            cell("4.9.0", "loss"),
            cell("4.8.0", "fail", failing_revision="0057_x"),
        ]
    ).splitlines()
    assert rows[2:] == [
        "| 4.8.0 | fail at 0057 |",
        "| 4.9.0 | loss (1) |",
        "| 4.10.0 | pass |",
    ]


def test_summary_keeps_the_lines_that_name_errors():
    output = "noise\nsqlalchemy.exc.DataError: bad\n[SQL: INSERT]\ntrailing noise"
    assert summary(output) == "sqlalchemy.exc.DataError: bad\n[SQL: INSERT]"
    assert summary("nothing useful") == "nothing useful"


def test_long_database_names_stay_apart():
    names = {
        database_name("full", "postgresql+via-3.7.0-3.10.3-4.9.2" * 2, tag)
        for tag in ("5.0.0", "5.1.0")
    }
    assert len(names) == 2
    assert all(len(name) <= 63 for name in names)
