import sys
from pathlib import Path

import pytest
from sqlalchemy.exc import OperationalError
from tools import generate_test_data
from tools.seeding import preflight
from tools.seeding.cli import parse_args
from tools.seeding.problems import DOCS

from handler.database import db_rom_handler

SMALL = ["--roms=20", "--platforms=2", "--users=1", "--collections=1"]
SMALL += ["--play-sessions=2", "--no-images"]


def run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *flags: str) -> int:
    monkeypatch.setattr(db_rom_handler, "invalidate_filter_values_cache", lambda: None)
    monkeypatch.setattr(generate_test_data, "invalidate_all_cached_feeds", lambda: None)
    folders = [
        f"--{name}-path={tmp_path / name}"
        for name in ("resources", "assets", "library")
    ]
    monkeypatch.setattr(sys, "argv", ["seeder", *folders, *flags])
    return generate_test_data.main()


def test_help_shows_groups_examples_and_the_docs(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["seeder", "--help"])

    with pytest.raises(SystemExit) as stopped:
        generate_test_data.main()

    out = capsys.readouterr().out
    assert stopped.value.code == 0
    for heading in ("How much to seed", "Files on disk", "Cover art", "Examples"):
        assert heading in out
    assert DOCS in out


def test_the_defaults_make_a_library_small_enough_to_use(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "argv", ["seeder"])

    args = parse_args()

    assert (args.roms, args.play_sessions) == (2000, 1000)


@pytest.mark.parametrize(
    ("flag", "said"),
    [
        ("--roms=5", "--roms must be at least 10"),
        ("--users=0", "--users must be at least 1"),
        ("--platforms=0", "--platforms must be at least 1"),
        ("--batch-size=0", "--batch-size must be at least 1"),
        ("--soundtrack-share=2", "--soundtrack-share must be from 0 to 1"),
        ("--tracks-per-soundtrack=1", "--tracks-per-soundtrack must be at least 3"),
        ("--roms=many", "invalid int value"),
        ("--wip-e", "unrecognized arguments"),
    ],
)
def test_a_bad_option_says_what_is_wrong_before_touching_anything(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    flag: str,
    said: str,
) -> None:
    with pytest.raises(SystemExit) as stopped:
        run(monkeypatch, tmp_path, *SMALL, flag)

    err = capsys.readouterr().err
    assert stopped.value.code == 2
    assert "[bad-option]" in err and said in err and "--help" in err
    assert not any(tmp_path.iterdir())


def test_the_plan_names_the_database_and_folders_without_the_password(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(monkeypatch, tmp_path, *SMALL, "--wipe") == 0

    out = capsys.readouterr().out
    assert "Database:" in out and ":***@" in out
    assert str(tmp_path / "library") in out
    assert "EMPTIES" in out


def test_the_same_seed_twice_without_wipe_says_what_to_do(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(monkeypatch, tmp_path, *SMALL, "--wipe") == 0

    assert run(monkeypatch, tmp_path, *SMALL) == 1

    err = capsys.readouterr().err
    assert "[already-seeded]" in err and "--wipe" in err and "--seed" in err
    assert run(monkeypatch, tmp_path, "--check") == 0


def test_another_seed_adds_to_the_library(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert run(monkeypatch, tmp_path, *SMALL, "--wipe") == 0
    assert run(monkeypatch, tmp_path, *SMALL, "--seed=2") == 0


def test_a_database_without_the_current_tables_is_reported(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(preflight, "head_revision", lambda: "9999_not_applied")

    assert run(monkeypatch, tmp_path, *SMALL) == 1

    err = capsys.readouterr().err
    assert "[old-schema]" in err and "uv run alembic upgrade head" in err


def test_an_unreachable_database_says_where_it_looked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def refused(*_: object) -> None:
        raise OperationalError("SELECT 1", {}, Exception("connection refused"))

    monkeypatch.setattr(preflight, "database", refused)

    assert run(monkeypatch, tmp_path, *SMALL) == 1

    err = capsys.readouterr().err
    assert "[cannot-connect]" in err and "connection refused" in err
    assert "DB_HOST" in err and DOCS in err


def test_a_folder_that_cannot_be_written_is_reported_before_seeding(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "library").write_text("a file, not a folder")

    assert run(monkeypatch, tmp_path, *SMALL) == 1

    err = capsys.readouterr().err
    assert "[folder]" in err and "--library-path" in err


def test_a_crash_says_which_step_and_table_failed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(*_: object) -> None:
        raise ValueError("boom")

    monkeypatch.setattr(generate_test_data, "note_rows", broken)

    assert run(monkeypatch, tmp_path, *SMALL, "--roms=200", "--wipe") == 1

    err = capsys.readouterr().err
    assert "[unexpected]" in err and "boom" in err
    assert "while building roms 1 to 200" in err
    assert "Traceback" in err and "--wipe" in err
