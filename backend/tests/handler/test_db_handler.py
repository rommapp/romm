from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.engine import Dialect
from sqlalchemy.exc import IntegrityError
from tests.factories import (
    make_firmware,
    make_platform,
    make_rom,
    make_save,
    make_screenshot,
    make_state,
)
from tests.sql_dialects import MARIADB_DIALECT, POSTGRESQL_DIALECT, compile_sql

from handler.auth.base_handler import auth_handler
from handler.auth.rom_visibility import UNRESTRICTED
from handler.database import (
    db_firmware_handler,
    db_platform_handler,
    db_rom_handler,
    db_save_handler,
    db_screenshot_handler,
    db_state_handler,
    db_user_handler,
)
from handler.database.base_handler import sync_session
from models.assets import Save, Screenshot, State
from models.platform import Platform
from models.rom import HAS_FILE_ON_DISK_FILTERS, Rom
from models.user import Role, User


def test_platforms():
    platform = make_platform("test_platform_slug", name="test_platform")

    platforms = db_platform_handler.get_platforms()
    assert len(platforms) == 1

    fetched = db_platform_handler.get_platform_by_fs_slug(platform.fs_slug)
    assert fetched is not None
    assert fetched.name == "test_platform"

    db_platform_handler.mark_missing_platforms([])
    platforms = db_platform_handler.get_platforms()
    assert len(platforms) == 1


LONG_AGO = datetime(2020, 1, 1, tzinfo=timezone.utc)


def test_mark_missing_platforms_writes_only_rows_that_change():
    # A client syncing by `updated_after` must not download flagged rows again.
    gone = make_platform("gone", missing_from_fs=True, updated_at=LONG_AGO)
    newly_gone = make_platform("newly-gone", updated_at=LONG_AGO)
    kept = make_platform("kept", updated_at=LONG_AGO)
    roms = [
        make_rom(platform, name, missing_from_fs=missing, updated_at=LONG_AGO)
        for platform, name, missing in [
            (gone, "Old", True),
            (gone, "New", False),
            (newly_gone, "Game", False),
            (kept, "Game", False),
        ]
    ]

    returned = db_platform_handler.mark_missing_platforms(["kept"])

    assert [(p.fs_slug, p.missing_from_fs) for p in returned] == [
        ("gone", True),
        ("newly-gone", True),
    ]
    with sync_session() as session:
        platforms = [session.get_one(Platform, p.id) for p in (gone, newly_gone, kept)]
        assert [p.missing_from_fs for p in platforms] == [True, True, False]
        assert [p.updated_at.year > 2020 for p in platforms] == [False, True, False]
        stored = [session.get_one(Rom, rom.id) for rom in roms]
        assert [r.missing_from_fs for r in stored] == [True, True, True, False]
        assert [r.updated_at.year > 2020 for r in stored] == [False, True, True, False]


def test_mark_missing_firmware_writes_only_rows_that_change():
    platform = make_platform("gone")
    make_firmware(platform, "a.bin", missing=True, updated_at=LONG_AGO)
    make_firmware(platform, "b.bin", updated_at=LONG_AGO)

    db_firmware_handler.mark_missing_firmware(platform.id, [])
    # The rows it returns are read before the write.
    returned = db_firmware_handler.mark_missing_firmware(platform.id, [])

    assert [
        (f.file_name, f.missing_from_fs, f.updated_at.year > 2020) for f in returned
    ] == [("a.bin", True, False), ("b.bin", True, True)]


FILELESS_KINDS = pytest.mark.parametrize(
    "fileless",
    [
        {"is_physical": True, "fs_path": ".physical"},
        {"is_metadata_only": True, "fs_path": ".steam"},
    ],
    ids=["physical", "metadata_only"],
)


def _add_physical_rom(
    platform: Platform,
    name: str = "Physical Game",
    fileless: dict[str, Any] | None = None,
) -> Rom:
    kind = fileless or {"is_physical": True, "fs_path": ".physical"}
    return make_rom(
        platform,
        name,
        fs_extension="",
        fs_size_bytes=0,
        **(kind | {"fs_path": f"{platform.slug}/roms/{kind['fs_path']}"}),
    )


@FILELESS_KINDS
def test_mark_missing_roms_skips_physical(
    rom: Rom, platform: Platform, fileless: dict[str, Any]
):
    physical = _add_physical_rom(platform, fileless=fileless)

    # An empty keep-list would normally flag every rom on the platform as missing.
    still_missing = db_rom_handler.mark_missing_roms(platform.id, [])

    missing_ids = {r.id for r in still_missing}
    assert rom.id in missing_ids
    assert physical.id not in missing_ids

    refreshed = db_rom_handler.get_rom(physical.id)
    assert refreshed is not None
    assert refreshed.missing_from_fs is False


@FILELESS_KINDS
def test_get_roms_scalar_missing_excludes_physical(
    platform: Platform, fileless: dict[str, Any]
):
    physical = _add_physical_rom(platform, fileless=fileless)
    # Even if a physical rom is erroneously flagged, it must not be returned as
    # missing (the cleanup task hard-deletes whatever this query returns).
    db_rom_handler.update_rom(physical.id, {"missing_from_fs": True})

    missing = db_rom_handler.get_roms_scalar(platform_ids=[platform.id], missing=True)
    assert physical.id not in {r.id for r in missing}


def test_get_roms_scalar_physical_filter(rom: Rom, platform: Platform):
    physical = _add_physical_rom(platform)

    only_physical = db_rom_handler.get_roms_scalar(
        platform_ids=[platform.id], physical=True
    )
    assert {r.id for r in only_physical} == {physical.id}

    no_physical = db_rom_handler.get_roms_scalar(
        platform_ids=[platform.id], physical=False
    )
    assert {r.id for r in no_physical} == {rom.id}


def test_roms(rom: Rom, platform: Platform):
    make_rom(platform, "test_rom_2")

    roms = db_rom_handler.get_roms_scalar(platform_ids=[platform.id])
    assert len(roms) == 2

    rom_1 = db_rom_handler.get_rom(roms[0].id)
    assert rom_1 is not None
    assert rom_1.fs_name == "test_rom.zip"

    db_rom_handler.update_rom(roms[1].id, {"fs_name": "test_rom_2_updated"})
    rom_2 = db_rom_handler.get_rom(roms[1].id)
    assert rom_2 is not None
    assert rom_2.fs_name == "test_rom_2_updated"

    db_rom_handler.delete_rom(rom.id)

    roms = db_rom_handler.get_roms_scalar(platform_ids=[platform.id])
    assert len(roms) == 1

    db_rom_handler.mark_missing_roms(rom_2.platform_id, [])

    roms = db_rom_handler.get_roms_scalar(platform_ids=[platform.id])
    assert len(roms) == 1


def test_multi_file_rom_backref_survives_session_close(multi_file_rom: Rom):
    """Multi-file ROM downloads read `file.rom.full_path` after the handler
    session closes. The detail loaders eager-load `Rom.files` but not the
    reverse `RomFile.rom` relationship, so without the backref being populated
    this raises `DetachedInstanceError` (a 500 on the download endpoint).
    """
    folder_path = f"{multi_file_rom.fs_path}/{multi_file_rom.fs_name}"

    # `multi_file_rom` is returned by `get_rom`, with the session already closed.
    assert len(multi_file_rom.files) == 2
    for file in multi_file_rom.files:
        # All of these dereference `file.rom` on a now-detached instance.
        assert file.rom.full_path == folder_path
        assert file.is_top_level
        assert file.file_name_for_download() == file.file_name

    # `get_roms_by_ids` (used by the bulk zip download) must behave the same.
    by_ids = db_rom_handler.get_roms_by_ids([multi_file_rom.id])
    assert len(by_ids) == 1
    for file in by_ids[0].files:
        assert file.rom.full_path == folder_path


def test_rom_files_for_rom_id_loads_backref(multi_file_rom: Rom):
    """The scan/metadata-matching fallback fetches a ROM's files on demand and
    reads `RomFile.is_top_level` -> `RomFile.rom.full_path`. The backref must be
    eager-loaded so it survives the handler session closing.
    """
    folder_path = f"{multi_file_rom.fs_path}/{multi_file_rom.fs_name}"

    files = db_rom_handler.rom_files_for_rom_id(multi_file_rom.id)
    assert len(files) == 2
    for file in files:
        # Both dereference `file.rom` on a now-detached instance.
        assert file.rom.full_path == folder_path
        assert file.is_top_level


def test_filter_last_played(rom: Rom, platform: Platform, admin_user: User):
    second_rom = make_rom(platform, "test_rom_unplayed")
    db_rom_handler.add_rom_user(rom_id=second_rom.id, user_id=admin_user.id)

    rom_user = db_rom_handler.get_rom_user(rom.id, admin_user.id)
    assert rom_user is not None

    db_rom_handler.update_rom_user(
        rom_user.id, {"last_played": datetime(2024, 1, 1, tzinfo=timezone.utc)}
    )

    played_roms = db_rom_handler.get_roms_scalar(
        user_id=admin_user.id, last_played=True
    )
    assert {r.id for r in played_roms} == {rom.id}

    unplayed_roms = db_rom_handler.get_roms_scalar(
        user_id=admin_user.id, last_played=False
    )
    assert {r.id for r in unplayed_roms} == {second_rom.id}


def test_filter_by_search_term_with_multiple_terms(platform: Platform):
    rom_wwe = make_rom(
        platform,
        "WWE SmackDown! Here Comes the Pain",
        fs_stem="WWE_SmackDown_Here_Comes_the_Pain",
    )
    rom_wcw = make_rom(platform, "WCW Nitro", fs_stem="WCW_Nitro")
    rom_tna = make_rom(platform, "TNA Impact!", fs_stem="TNA_Impact")
    _rom_non_matching = make_rom(
        platform, "Super Mario World", fs_stem="Super_Mario_World"
    )

    # Test with multiple search terms
    search_term = "WWE|WCW|TNA|wrestling"
    filtered_roms = db_rom_handler.get_roms_scalar(search_term=search_term)

    expected_rom_ids = {rom_wwe.id, rom_wcw.id, rom_tna.id}
    actual_rom_ids = {r.id for r in filtered_roms}
    assert actual_rom_ids == expected_rom_ids

    # Test with a term that doesn't match anything
    search_term_no_match = "nonexistent"
    filtered_roms_no_match = db_rom_handler.get_roms_scalar(
        search_term=search_term_no_match
    )
    assert len(filtered_roms_no_match) == 0

    # Test with a single search term
    search_term_single = "WWE"
    filtered_roms_single = db_rom_handler.get_roms_scalar(
        search_term=search_term_single
    )
    expected_rom_ids_single = {rom_wwe.id}
    actual_rom_ids_single = {r.id for r in filtered_roms_single}
    assert actual_rom_ids_single == expected_rom_ids_single


def test_filter_by_search_term_multi_word_and_ranking(platform: Platform):
    def _add(name: str) -> Rom:
        return make_rom(platform, name, fs_stem=name.replace(" ", "_"))

    ff = _add("Final Fantasy")
    ff7 = _add("Final Fantasy VII")
    fantasy_final = _add("Fantasy Final")  # both words, reversed order
    _add("Final Combat")  # only "final"
    _add("Angelique - Voice Fantasy")  # only "fantasy"
    _add("Super Mario World")  # neither word

    results = db_rom_handler.get_roms_scalar(search_term="final fantasy")
    result_ids = [r.id for r in results]

    # Only titles containing BOTH words appear (AND semantics).
    assert set(result_ids) == {ff.id, ff7.id, fantasy_final.id}

    # Exact-order phrase matches rank above the reversed-order match.
    assert result_ids.index(ff.id) < result_ids.index(fantasy_final.id)
    assert result_ids.index(ff7.id) < result_ids.index(fantasy_final.id)

    # The relevance ORDER BY must also survive the group_by_meta_id subquery
    # wrapping used by the gallery (each ROM here is its own group).
    grouped = db_rom_handler.get_roms_scalar(
        search_term="final fantasy", group_by_meta_id=True
    )
    grouped_ids = [r.id for r in grouped]
    assert set(grouped_ids) == {ff.id, ff7.id, fantasy_final.id}
    assert grouped_ids.index(ff.id) < grouped_ids.index(fantasy_final.id)
    assert grouped_ids.index(ff7.id) < grouped_ids.index(fantasy_final.id)

    # An explicit sort takes priority over relevance: ordering by name asc puts
    # "Fantasy Final" first (relevance is only the tiebreaker here).
    explicit = db_rom_handler.get_roms_scalar(
        search_term="final fantasy", order_by="name", order_dir="asc"
    )
    explicit_ids = [r.id for r in explicit]
    assert explicit_ids.index(fantasy_final.id) < explicit_ids.index(ff.id)


def _ranked(search_term: str, order_by: str = "", order_dir: str = "asc") -> list[int]:
    roms = db_rom_handler.get_roms_scalar(
        search_term=search_term, order_by=order_by, order_dir=order_dir
    )
    return [rom.id for rom in roms]


def test_search_ranks_exact_titles_then_name_prefixes(platform: Platform):
    def _add(name: str, aliases: list[str]) -> Rom:
        return make_rom(platform, name, igdb_metadata={"alternative_names": aliases})

    crisis_core = _add(
        "Crisis Core: Final Fantasy VII", ["Crisis Core: Final Fantasy 7"]
    )
    dirge = _add("Dirge of Cerberus: Final Fantasy VII", [])
    ff7 = _add("Final Fantasy VII", ["FF7", "Final Fantasy 7"])
    remake = _add("Final Fantasy VII Remake", ["Final Fantasy 7 Remake"])
    moby_titled = make_rom(
        platform,
        "Seventh Fantasy",
        moby_metadata={"alternate_titles": ["FINAL FANTASY VII"]},
    )

    # An alias equal to the search beats one that only holds it.
    assert _ranked("final fantasy 7") == [ff7.id, crisis_core.id, remake.id]

    # Exact name or alias first, then names the search starts, then the rest.
    assert _ranked("Final  Fantasy VII") == [
        ff7.id,
        moby_titled.id,
        remake.id,
        crisis_core.id,
        dirge.id,
    ]

    # The rank only leads; an explicit sort keeps its order.
    assert _ranked("final fantasy vii", order_by="name") == [
        crisis_core.id,
        dirge.id,
        ff7.id,
        remake.id,
        moby_titled.id,
    ]

    # A one-word search ranks too, though it has no phrase to score.
    fan_mod = _add("A FF7 Fan Mod", [])
    assert _ranked("ff7") == [ff7.id, fan_mod.id]


def test_search_ranks_a_name_prefix_only_where_a_word_ends(platform: Platform):
    ff7 = make_rom(platform, "Final Fantasy VII")
    ff8 = make_rom(platform, "Final Fantasy VIII")
    advent_children = make_rom(platform, "Final Fantasy VII: Advent Children")
    crisis_core = make_rom(platform, "Crisis Core: Final Fantasy VII")

    assert _ranked("final fantasy vii") == [
        ff7.id,
        advent_children.id,
        crisis_core.id,
        ff8.id,
    ]


@pytest.mark.parametrize(
    ("name", "search_term"),
    [
        ("Dr. Mario 64", "dr. mario"),
        ("Mario + Rabbids Kingdom Battle", "mario + rabbids"),
    ],
)
def test_search_ranks_a_name_prefix_holding_regex_characters(
    platform: Platform, name: str, search_term: str
):
    prefixed = make_rom(platform, name)
    # Ahead by name, so only the prefix rank puts the other first.
    holder = make_rom(platform, f"A {name} Fan Game")

    assert _ranked(search_term) == [prefixed.id, holder.id]


def test_search_relevance_ignores_the_sort_direction(platform: Platform):
    make_rom(platform, "Final Fantasy VII")
    make_rom(platform, "Crisis Core: Final Fantasy VII")
    make_rom(platform, "Dirge of Cerberus: Final Fantasy VII")

    assert _ranked("final fantasy vii", order_dir="desc") == _ranked(
        "final fantasy vii", order_dir="asc"
    )


def test_search_ranks_the_phrase_above_its_words_apart(platform: Platform):
    apart = make_rom(platform, "A Zelda Legend")
    phrase = make_rom(platform, "The Legend Zelda Story")

    assert _ranked("legend zelda") == [phrase.id, apart.id]


@pytest.mark.parametrize("dialect", [MARIADB_DIALECT, POSTGRESQL_DIALECT])
def test_search_relevance_reads_the_matched_rows_not_a_fulltext_index(
    dialect: Dialect,
):
    query, _ = db_rom_handler.get_roms_query(search_term="legend zelda")

    order_sql = compile_sql(query, dialect).split("ORDER BY")[-1]

    assert "MATCH" not in order_sql
    assert "LIKE" in order_sql


def test_search_ranks_a_name_prefix_ending_in_punctuation(platform: Platform):
    prefixed = make_rom(platform, "Mr.Driller")
    holder = make_rom(platform, "Adventures of Mr. Driller")

    assert _ranked("mr.") == [prefixed.id, holder.id]


@pytest.mark.parametrize(
    "alias", ['Say "Cheese"', "Pokémon Rouge", "ŌKAMI Den", "Chrono\tTrigger"]
)
def test_search_ranks_exact_aliases_with_escaped_characters(
    platform: Platform, alias: str
):
    titled = make_rom(
        platform, f"{alias} Edition", igdb_metadata={"alternative_names": [alias]}
    )
    untitled = make_rom(
        platform,
        f"{alias} Advent",
        igdb_metadata={"alternative_names": [f"{alias} Advent"]},
    )

    roms = db_rom_handler.get_roms_scalar(search_term=" ".join(alias.lower().split()))

    assert [rom.id for rom in roms] == [titled.id, untitled.id]


@pytest.mark.parametrize("stored", ["Final  Fantasy  VII", "Final\tFantasy\nVII"])
def test_search_ranks_exact_titles_stored_with_uneven_spacing(
    platform: Platform, stored: str
):
    spaced = make_rom(platform, stored)
    longer = make_rom(platform, "Final Fantasy VII Remake")
    contains = make_rom(platform, "Crisis Core: Final Fantasy VII")

    roms = db_rom_handler.get_roms_scalar(search_term="final fantasy vii")

    assert [rom.id for rom in roms] == [spaced.id, longer.id, contains.id]


@pytest.mark.parametrize(
    ("search_term", "expected"),
    [
        # "7" is too short for the FULLTEXT index.
        ("final fantasy 7", {"Final Fantasy 7"}),
        # "the" is an InnoDB stopword, "of" both short and a stopword.
        ("the legend zelda", {"The Legend of Zelda"}),
        ("legend of zelda", {"The Legend of Zelda"}),
        # No word the index holds, so LIKE alone decides.
        ("x-2", {"Final Fantasy X-2"}),
        # The index holds "dr." as "dr", too short to require.
        ("dr. mario", {"Dr. Mario"}),
        # Punctuation is a space, so `_` finds the `-` and is never a LIKE wildcard.
        ("x_2", {"Final Fantasy X-2"}),
        ("x%2", {"Final Fantasy X-2"}),
    ],
)
def test_filter_by_search_term_words_fulltext_cannot_index(
    platform: Platform, search_term: str, expected: set[str]
):
    for name in (
        "Final Fantasy 7",
        "Final Fantasy X-2",
        "Final Fantasy",
        "Dr. Mario",
        "The Legend of Zelda",
        "Zelda II The Adventure of Link",
    ):
        # Spaced like a real dump, so the filename splits into the same words.
        make_rom(platform, name, fs_stem=f"{name} (USA)")

    results = db_rom_handler.get_roms_scalar(search_term=search_term)

    assert {r.name for r in results} == expected


def test_sibling_roms_empty_fs_name_no_tags_not_matched(platform: Platform):
    """ROMs with empty fs_name_no_tags should NOT be matched as siblings.

    Japanese ROMs often have names starting with region tags (e.g., "(Japan) Sonic Jam.iso"),
    which results in an empty fs_name_no_tags. Without a guard, all such ROMs on the same
    platform would incorrectly be matched as siblings of each other.
    """
    rom1 = make_rom(
        platform,
        "(Japan) Game A",
        fs_extension="iso",
        fs_name_no_tags="",  # Empty due to leading region tag
    )
    rom2 = make_rom(
        platform,
        "(Japan) Game B",
        fs_extension="iso",
        fs_name_no_tags="",  # Empty due to leading region tag
    )

    loaded_rom1 = db_rom_handler.get_rom(rom1.id)
    loaded_rom2 = db_rom_handler.get_rom(rom2.id)
    assert loaded_rom1 is not None
    assert loaded_rom2 is not None

    # ROMs with empty fs_name_no_tags should NOT be siblings of each other
    sibling_ids1 = {s.id for s in loaded_rom1.sibling_roms}
    sibling_ids2 = {s.id for s in loaded_rom2.sibling_roms}
    assert rom2.id not in sibling_ids1
    assert rom1.id not in sibling_ids2


def test_sibling_roms_fs_name_no_tags_not_matched(platform: Platform):
    """ROMs with matching fs_name_no_tags but no shared metadata ID should NOT
    be matched as siblings. Sibling matching is based only on metadata IDs.
    """
    rom1 = make_rom(
        platform, "Sonic Jam (USA)", fs_extension="iso", fs_name_no_tags="Sonic Jam"
    )
    rom2 = make_rom(
        platform, "Sonic Jam (Japan)", fs_extension="iso", fs_name_no_tags="Sonic Jam"
    )

    loaded_rom1 = db_rom_handler.get_rom(rom1.id)
    loaded_rom2 = db_rom_handler.get_rom(rom2.id)
    assert loaded_rom1 is not None
    assert loaded_rom2 is not None

    # ROMs with same fs_name_no_tags but no metadata IDs should NOT be siblings
    sibling_ids1 = {s.id for s in loaded_rom1.sibling_roms}
    sibling_ids2 = {s.id for s in loaded_rom2.sibling_roms}
    assert rom2.id not in sibling_ids1
    assert rom1.id not in sibling_ids2


def test_group_by_meta_id_with_empty_fs_name_no_tags(platform: Platform):
    """ROMs with no metadata IDs should each get their own group when using
    group_by_meta_id, not be grouped into a single catch-all group.
    """
    rom_names = ["(Japan) Game A", "(Japan) Game B", "(Japan) Game C"]
    for name in rom_names:
        make_rom(
            platform,
            name,
            fs_extension="iso",
            fs_name_no_tags="",  # Empty due to leading region tag
        )

    roms = db_rom_handler.get_roms_scalar(
        platform_ids=[platform.id],
        order_by="name",
        order_dir="asc",
        group_by_meta_id=True,
    )
    # All 3 ROMs should be shown, not collapsed into 1
    assert len(roms) == len(rom_names)


def test_group_by_meta_id_prefers_full_release_over_prerelease(platform: Platform):
    """A pre-release must not represent its group just by sorting first.

    "(Demo)" sorts ahead of "(USA)", so the filename tiebreaker alone hands the
    gallery entry to the demo.
    """
    for tag in ["(Demo)", "(USA)"]:
        name = f"Sonic {tag}"
        make_rom(platform, name, fs_name_no_tags="Sonic", igdb_id=1234)

    roms = db_rom_handler.get_roms_scalar(
        platform_ids=[platform.id],
        order_by="name",
        order_dir="asc",
        group_by_meta_id=True,
    )

    assert [r.fs_name_no_ext for r in roms] == ["Sonic (USA)"]


def _add_sibling(platform: Platform, tag: str, igdb_id: int, regions: list[str]):
    name = f"Sonic {tag}"
    return make_rom(
        platform, name, fs_name_no_tags="Sonic", igdb_id=igdb_id, regions=regions
    )


def _grouped_names(platform: Platform) -> list[str]:
    return [
        rom.fs_name_no_ext
        for rom in db_rom_handler.get_roms_scalar(
            platform_ids=[platform.id],
            order_by="name",
            order_dir="asc",
            group_by_meta_id=True,
        )
    ]


def test_primary_region_mirrors_the_first_parsed_region(platform: Platform):
    """The generated column tracks regions[0] without the scan writing it."""
    rom = _add_sibling(platform, "(USA, Europe)", 4321, ["USA", "Europe"])

    refreshed = db_rom_handler.get_rom(rom.id)
    assert refreshed is not None
    assert refreshed.generated_primary_region == "USA"


def test_primary_region_is_null_without_region_tags(platform: Platform):
    rom = _add_sibling(platform, "(Unknown)", 4322, [])

    refreshed = db_rom_handler.get_rom(rom.id)
    assert refreshed is not None
    assert refreshed.generated_primary_region is None


def test_group_by_meta_id_prefers_the_higher_priority_region(platform: Platform):
    """The default priority puts USA ahead of Japan.

    "(Japan)" sorts before "(USA)", so the filename tiebreaker alone hands the
    gallery entry to the Japanese release.
    """
    _add_sibling(platform, "(Japan)", 2345, ["Japan"])
    _add_sibling(platform, "(USA)", 2345, ["USA"])

    assert _grouped_names(platform) == ["Sonic (USA)"]


def test_group_by_meta_id_keeps_an_unprioritized_region_group(platform: Platform):
    """A region absent from the priority list still represents a group of one."""
    _add_sibling(platform, "(Korea)", 3456, ["Korea"])

    assert _grouped_names(platform) == ["Sonic (Korea)"]


def test_group_by_meta_id_ranks_region_below_release_status(platform: Platform):
    """A demo of the preferred region loses to a full release of any region.

    A pre-release is not a substitute for the game, so release status outranks
    region rather than the other way round.
    """
    _add_sibling(platform, "(USA) (Demo)", 4567, ["USA"])
    _add_sibling(platform, "(Japan)", 4567, ["Japan"])

    assert _grouped_names(platform) == ["Sonic (Japan)"]


def test_group_by_meta_id_ties_names_sharing_a_region_shortcode(
    platform: Platform,
):
    """Holland and Netherlands both configure as "nl", so neither outranks the
    other and the filename tiebreak decides.

    The filenames deliberately sort opposite to the order the reverse shortcode
    map emits those two names in, so ranking them separately picks the Holland
    rom and ranking them equally picks the alphabetically first one.
    """
    _add_sibling(platform, "(NL-a)", 5678, ["Netherlands"])
    _add_sibling(platform, "(NL-b)", 5678, ["Holland"])

    with patch(
        "handler.database.roms_handler.cm.get_config",
        return_value=SimpleNamespace(SCAN_REGION_PRIORITY=["nl"]),
    ):
        assert _grouped_names(platform) == ["Sonic (NL-a)"]


def test_group_by_meta_id_keeps_a_prerelease_only_group(platform: Platform):
    """A game that exists only as a pre-release still gets a gallery entry."""
    name = "Unreleased Game (Proto)"
    make_rom(platform, name, fs_name_no_tags="Unreleased Game", igdb_id=5678)

    roms = db_rom_handler.get_roms_scalar(
        platform_ids=[platform.id],
        order_by="name",
        order_dir="asc",
        group_by_meta_id=True,
    )

    assert [r.fs_name_no_ext for r in roms] == [name]


def test_natural_sort_order(platform: Platform):
    """Numbers in names should sort numerically, not lexicographically."""
    for name in ["Game 10", "Game 2", "Game 1"]:
        make_rom(platform, name)

    roms = db_rom_handler.get_roms_scalar(
        platform_ids=[platform.id], order_by="name", order_dir="asc"
    )
    assert [r.name for r in roms] == ["Game 1", "Game 2", "Game 10"]


def test_article_stripping_sort(platform: Platform):
    """Leading articles (the, a, an) are stripped when sorting, case-insensitively."""
    for name in ["Zelda", "The Legend", "A Quest"]:
        make_rom(platform, name)

    roms = db_rom_handler.get_roms_scalar(
        platform_ids=[platform.id], order_by="name", order_dir="asc"
    )
    # "The Legend" → sorts as "legend", "A Quest" → "quest", "Zelda" → "zelda"
    assert [r.name for r in roms] == ["The Legend", "A Quest", "Zelda"]


def test_custom_name_sort_key_overrides_name_sort_order(platform: Platform):
    for name, sort_override in [
        ("Display Z", "Alpha"),
        ("Display M", None),
        ("Display A", "Zulu"),
    ]:
        # A custom key pins ordering; without one it derives from `name`.
        make_rom(platform, name, name_sort_key=sort_override)

    roms = db_rom_handler.get_roms_scalar(
        platform_ids=[platform.id], order_by="name", order_dir="asc"
    )
    assert [r.name for r in roms] == ["Display Z", "Display M", "Display A"]


def test_get_missing_rom_ids(platform: Platform):
    """get_missing_rom_ids returns only the platform's flagged ROMs."""
    roms = []
    for i in range(4):
        rom = make_rom(platform, f"missing_rom_{i}", missing_from_fs=i < 2)
        roms.append(rom)

    assert db_rom_handler.get_missing_rom_ids(platform.id) == {
        roms[0].id,
        roms[1].id,
    }


def test_bulk_mark_present(platform: Platform):
    """bulk_mark_present sets missing_from_fs=False for the given ROM IDs."""
    roms = []
    for i in range(5):
        rom = make_rom(platform, f"rom_{i}", missing_from_fs=True)
        roms.append(rom)

    # Mark first 3 as present
    db_rom_handler.bulk_mark_present(platform.id, [r.id for r in roms[:3]])

    for r in roms[:3]:
        updated = db_rom_handler.get_rom(r.id)
        assert updated is not None
        assert updated.missing_from_fs is False

    for r in roms[3:]:
        updated = db_rom_handler.get_rom(r.id)
        assert updated is not None
        assert updated.missing_from_fs is True


def test_bulk_mark_present_skips_already_present(platform: Platform):
    """bulk_mark_present leaves updated_at untouched for already-present ROMs.

    Regression: an unchanged (already present) ROM must not be re-stamped on
    each scan, so `updated_after`-based incremental consumers stay usable.
    """
    present = make_rom(platform, "rom_present", missing_from_fs=False)
    missing = make_rom(platform, "rom_missing", missing_from_fs=True)

    present_before = db_rom_handler.get_rom(present.id)
    assert present_before is not None
    present_updated_at = present_before.updated_at

    db_rom_handler.bulk_mark_present(platform.id, [present.id, missing.id])

    # Already-present ROM is not re-stamped.
    present_after = db_rom_handler.get_rom(present.id)
    assert present_after is not None
    assert present_after.missing_from_fs is False
    assert present_after.updated_at == present_updated_at

    # Actually-missing ROM is flipped to present.
    missing_after = db_rom_handler.get_rom(missing.id)
    assert missing_after is not None
    assert missing_after.missing_from_fs is False


def test_bulk_mark_present_empty_list(platform: Platform):
    """bulk_mark_present with an empty list is a no-op."""
    rom = make_rom(platform, "rom_lonely", missing_from_fs=True)

    db_rom_handler.bulk_mark_present(platform.id, [])

    updated = db_rom_handler.get_rom(rom.id)
    assert updated is not None
    assert updated.missing_from_fs is True


def test_bulk_mark_present_chunking(platform: Platform):
    """bulk_mark_present handles >1000 IDs via internal chunking."""
    # One transaction rather than a thousand round trips through add_rom: the
    # chunking is what's under test, not the insert path.
    with sync_session.begin() as s:
        roms = [
            Rom(
                platform_id=platform.id,
                name=f"rom_{i}",
                slug=f"rom-{i}",
                fs_name=f"rom_{i}.zip",
                fs_name_no_tags=f"rom_{i}",
                fs_name_no_ext=f"rom_{i}",
                fs_extension="zip",
                fs_path=f"{platform.slug}/roms",
                missing_from_fs=True,
            )
            for i in range(1050)
        ]
        s.add_all(roms)
        s.flush()
        all_ids = [r.id for r in roms]

    db_rom_handler.bulk_mark_present(platform.id, all_ids)

    # Spot-check a few across chunk boundaries
    for idx in [0, 999, 1000, 1049]:
        updated = db_rom_handler.get_rom(all_ids[idx])
        assert updated is not None
        assert updated.missing_from_fs is False


def test_get_roms_by_fs_name_keys_on_full_path(platform: Platform):
    """Identically-named files in different folders must stay distinct: the
    result is keyed on full path (fs_path/fs_name), not just the file name."""
    root = make_rom(platform, "dup_root", fs_stem="Game")
    nested = make_rom(
        platform, "dup_nested", fs_stem="Game", fs_path=f"{platform.slug}/roms/Hacks"
    )

    result = db_rom_handler.get_roms_by_fs_name(platform.id, ["Game.zip"])

    assert set(result) == {
        f"{platform.slug}/roms/Game.zip",
        f"{platform.slug}/roms/Hacks/Game.zip",
    }
    assert result[f"{platform.slug}/roms/Game.zip"].id == root.id
    assert result[f"{platform.slug}/roms/Hacks/Game.zip"].id == nested.id


def test_mark_missing_roms_small_platform(platform: Platform):
    """mark_missing_roms correctly identifies missing ROMs with a small keep list."""
    rom_a = make_rom(platform, "rom_a")
    rom_b = make_rom(platform, "rom_b")
    make_rom(platform, "rom_c")

    # Keep only rom_a and rom_c (keep-list holds full paths)
    missing = db_rom_handler.mark_missing_roms(
        platform.id,
        [f"{platform.slug}/roms/rom_a.zip", f"{platform.slug}/roms/rom_c.zip"],
    )

    assert len(missing) == 1
    assert missing[0].fs_name == "rom_b.zip"

    # Regression: returned (detached) instances must carry `fs_path` so callers
    # can read `rom.full_path` after the session closes without a
    # DetachedInstanceError (the missing-rom warning in scan.py does exactly
    # that).
    assert "fs_path" not in sa_inspect(missing[0]).unloaded
    assert missing[0].full_path == f"{platform.slug}/roms/rom_b.zip"

    updated_b = db_rom_handler.get_rom(rom_b.id)
    assert updated_b is not None
    assert updated_b.missing_from_fs is True

    updated_a = db_rom_handler.get_rom(rom_a.id)
    assert updated_a is not None
    assert updated_a.missing_from_fs is False


def test_mark_missing_roms_large_platform(platform: Platform):
    """mark_missing_roms correctly identifies missing ROMs with a large keep list."""
    rom_present = make_rom(platform, "rom_present")
    rom_missing = make_rom(platform, "rom_missing")

    # Build a large keep list to verify mark_missing_roms() handles many entries.
    # Only rom_present.zip actually exists in DB; the rest are just filler.
    fs_roms_to_keep = [f"{platform.slug}/roms/rom_present.zip"] + [
        f"filler_{i}.zip" for i in range(501)
    ]

    missing = db_rom_handler.mark_missing_roms(platform.id, fs_roms_to_keep)

    assert len(missing) == 1
    assert missing[0].fs_name == "rom_missing.zip"

    updated_present = db_rom_handler.get_rom(rom_present.id)
    assert updated_present is not None
    assert updated_present.missing_from_fs is False

    updated_missing = db_rom_handler.get_rom(rom_missing.id)
    assert updated_missing is not None
    assert updated_missing.missing_from_fs is True


def test_mark_missing_roms_large_platform_all_present(platform: Platform):
    """When all ROMs are in the keep list, none should be marked missing."""
    roms = []
    for i in range(3):
        rom = make_rom(platform, f"rom_{i}")
        roms.append(rom)

    # Keep list has all real ROMs plus filler to exceed 500
    fs_roms_to_keep = [f"{platform.slug}/roms/rom_{i}.zip" for i in range(3)] + [
        f"filler_{i}.zip" for i in range(500)
    ]

    missing = db_rom_handler.mark_missing_roms(platform.id, fs_roms_to_keep)
    assert len(missing) == 0

    for rom in roms:
        updated = db_rom_handler.get_rom(rom.id)
        assert updated is not None
        assert updated.missing_from_fs is False


def test_mark_missing_roms_large_platform_all_missing(platform: Platform):
    """When no ROMs are in the keep list, all should be marked missing."""
    roms = []
    for i in range(3):
        rom = make_rom(platform, f"rom_{i}")
        roms.append(rom)

    # Keep list has only filler (none of the real ROMs)
    fs_roms_to_keep = [f"filler_{i}.zip" for i in range(501)]

    missing = db_rom_handler.mark_missing_roms(platform.id, fs_roms_to_keep)
    assert len(missing) == 3

    missing_names = {r.fs_name for r in missing}
    assert missing_names == {"rom_0.zip", "rom_1.zip", "rom_2.zip"}


def test_mark_missing_roms_does_not_affect_other_platforms(platform: Platform):
    """mark_missing_roms should only affect ROMs on the target platform."""
    other_platform = make_platform("other_platform_slug", name="other_platform")

    make_rom(platform, "target_rom")
    rom_on_other = make_rom(other_platform, "other_rom")

    # Use flip-based path (>500 items), keeping nothing on target platform
    fs_roms_to_keep = [f"filler_{i}.zip" for i in range(501)]
    missing = db_rom_handler.mark_missing_roms(platform.id, fs_roms_to_keep)

    assert len(missing) == 1
    assert missing[0].fs_name == "target_rom.zip"

    # Other platform's ROM should be untouched
    updated_other = db_rom_handler.get_rom(rom_on_other.id)
    assert updated_other is not None
    assert updated_other.missing_from_fs is False


def _add_missing_rom(platform: Platform, name: str, **hashes) -> Rom:
    return make_rom(platform, name, missing_from_fs=True, **hashes)


def test_get_matching_missing_rom_all_hashes_match(platform: Platform):
    """A missing ROM is matched when CRC, MD5, and SHA1 all match."""
    missing = _add_missing_rom(
        platform, "renamed", crc_hash="aabbccdd", md5_hash="md5val", sha1_hash="sha1val"
    )

    match = db_rom_handler.get_matching_missing_rom(
        platform_id=platform.id,
        crc_hash="aabbccdd",
        md5_hash="md5val",
        sha1_hash="sha1val",
    )
    assert match is not None
    assert match.id == missing.id


def test_get_matching_missing_rom_partial_hash_does_not_match(platform: Platform):
    """A shared CRC32 must not match when MD5/SHA1 differ (collision guard)."""
    _add_missing_rom(
        platform, "other", crc_hash="aabbccdd", md5_hash="md5val", sha1_hash="sha1val"
    )

    match = db_rom_handler.get_matching_missing_rom(
        platform_id=platform.id,
        crc_hash="aabbccdd",
        md5_hash="different",
        sha1_hash="different",
    )
    assert match is None


def test_get_matching_missing_rom_ambiguous_match_returns_none(platform: Platform):
    """When several missing entries share the same hashes, none is chosen.

    Reassociation must not move user data onto an arbitrary row, so an
    ambiguous set falls back to creating a new entry.
    """
    _add_missing_rom(
        platform, "dup_a", crc_hash="aabbccdd", md5_hash="md5val", sha1_hash="sha1val"
    )
    _add_missing_rom(
        platform, "dup_b", crc_hash="aabbccdd", md5_hash="md5val", sha1_hash="sha1val"
    )

    match = db_rom_handler.get_matching_missing_rom(
        platform_id=platform.id,
        crc_hash="aabbccdd",
        md5_hash="md5val",
        sha1_hash="sha1val",
    )
    assert match is None


def test_get_matching_missing_rom_requires_all_three_hashes(platform: Platform):
    """A partial hash set yields no match when there is no title id either."""
    _add_missing_rom(
        platform, "renamed", crc_hash="aabbccdd", md5_hash="md5val", sha1_hash="sha1val"
    )

    match = db_rom_handler.get_matching_missing_rom(
        platform_id=platform.id, crc_hash="aabbccdd", md5_hash="md5val"
    )
    assert match is None


def test_get_matching_missing_rom_matches_title_id_without_hashes(platform: Platform):
    """A non-hashable platform reassociates on the binary title id.

    Switch ROMs are never hashed, so a renamed file would otherwise be
    unrecoverable and land as a duplicate entry.
    """
    missing = _add_missing_rom(platform, "renamed", title_id="0100ABCD12340000")

    match = db_rom_handler.get_matching_missing_rom(
        platform_id=platform.id, title_id="0100ABCD12340000"
    )
    assert match is not None
    assert match.id == missing.id


def test_get_matching_missing_rom_hashes_take_precedence_over_title_id(
    platform: Platform,
):
    """A hash match wins over another missing entry sharing the title id."""
    by_hash = _add_missing_rom(
        platform,
        "by_hash",
        crc_hash="aabbccdd",
        md5_hash="md5val",
        sha1_hash="sha1val",
    )
    _add_missing_rom(platform, "by_title_id", title_id="GALE01")

    match = db_rom_handler.get_matching_missing_rom(
        platform_id=platform.id,
        crc_hash="aabbccdd",
        md5_hash="md5val",
        sha1_hash="sha1val",
        title_id="GALE01",
    )
    assert match is not None
    assert match.id == by_hash.id


def test_get_matching_missing_rom_falls_back_to_title_id_when_hashes_differ(
    platform: Platform,
):
    """A file moved into a folder with extra files keeps its title id."""
    missing = _add_missing_rom(
        platform,
        "moved",
        crc_hash="aabbccdd",
        md5_hash="md5val",
        sha1_hash="sha1val",
        title_id="GALE01",
    )

    match = db_rom_handler.get_matching_missing_rom(
        platform_id=platform.id,
        crc_hash="different",
        md5_hash="different",
        sha1_hash="different",
        title_id="GALE01",
    )
    assert match is not None
    assert match.id == missing.id


def test_get_matching_missing_rom_ambiguous_hashes_skip_title_id(
    platform: Platform,
):
    """Ambiguous hashes return None rather than letting the title id pick."""
    _add_missing_rom(
        platform, "dup_a", crc_hash="aabbccdd", md5_hash="md5val", sha1_hash="sha1val"
    )
    _add_missing_rom(
        platform, "dup_b", crc_hash="aabbccdd", md5_hash="md5val", sha1_hash="sha1val"
    )
    _add_missing_rom(platform, "by_title_id", title_id="GALE01")

    match = db_rom_handler.get_matching_missing_rom(
        platform_id=platform.id,
        crc_hash="aabbccdd",
        md5_hash="md5val",
        sha1_hash="sha1val",
        title_id="GALE01",
    )
    assert match is None


def test_get_matching_missing_rom_ambiguous_title_id_returns_none(platform: Platform):
    """Two missing entries sharing a title id leave the choice to a new entry."""
    _add_missing_rom(platform, "dup_a", title_id="0100ABCD12340000")
    _add_missing_rom(platform, "dup_b", title_id="0100ABCD12340000")

    match = db_rom_handler.get_matching_missing_rom(
        platform_id=platform.id, title_id="0100ABCD12340000"
    )
    assert match is None


def test_get_matching_missing_rom_ignores_present_roms(platform: Platform):
    """Only ROMs marked missing are eligible for reassociation."""
    make_rom(
        platform,
        "present_game",
        fs_stem="present",
        crc_hash="aabbccdd",
        md5_hash="md5val",
        sha1_hash="sha1val",
        missing_from_fs=False,
    )

    match = db_rom_handler.get_matching_missing_rom(
        platform_id=platform.id,
        crc_hash="aabbccdd",
        md5_hash="md5val",
        sha1_hash="sha1val",
    )
    assert match is None


def test_get_matching_missing_rom_scoped_to_platform(platform: Platform):
    """A missing ROM on another platform must not be matched."""
    other_platform = make_platform("other_platform_slug", name="other_platform")
    _add_missing_rom(
        other_platform,
        "elsewhere",
        crc_hash="aabbccdd",
        md5_hash="md5val",
        sha1_hash="sha1val",
    )

    match = db_rom_handler.get_matching_missing_rom(
        platform_id=platform.id,
        crc_hash="aabbccdd",
        md5_hash="md5val",
        sha1_hash="sha1val",
    )
    assert match is None


def test_get_matching_missing_rom_ignores_empty_hashes(platform: Platform):
    """Empty hashes must not match, so non-hashable platforms never reassociate."""
    _add_missing_rom(platform, "no_hash", crc_hash="", md5_hash="", sha1_hash="")

    match = db_rom_handler.get_matching_missing_rom(
        platform_id=platform.id, crc_hash="", md5_hash="", sha1_hash=""
    )
    assert match is None


def test_get_matching_missing_rom_falls_back_to_fs_name(platform: Platform):
    """A moved file can be recovered when its exact filename is unchanged."""
    missing = _add_missing_rom(platform, "Moved")

    match = db_rom_handler.get_matching_missing_rom(
        platform_id=platform.id, fs_name="Moved.zip"
    )

    assert match is not None
    assert match.id == missing.id


def test_get_matching_missing_rom_by_fs_name_ignores_present_rom(
    platform: Platform,
):
    """A ROM that is still on disk must not be reassociated by filename."""
    make_rom(platform, "Present", missing_from_fs=False)

    assert (
        db_rom_handler.get_matching_missing_rom(
            platform_id=platform.id, fs_name="Present.zip"
        )
        is None
    )


def test_get_matching_missing_rom_by_fs_name_is_case_sensitive(platform: Platform):
    """A case-insensitive collation must not let `game.zip` claim `Game.zip`."""
    _add_missing_rom(platform, "Game")

    assert (
        db_rom_handler.get_matching_missing_rom(
            platform_id=platform.id, fs_name="game.zip"
        )
        is None
    )


def test_get_matching_missing_rom_by_fs_name_rejects_ambiguous_match(
    platform: Platform,
):
    """When two missing ROMs share a filename, neither one is picked."""
    for folder in ("one", "two"):
        make_rom(
            platform,
            "Duplicate",
            fs_path=f"{platform.slug}/roms/{folder}",
            missing_from_fs=True,
        )

    assert (
        db_rom_handler.get_matching_missing_rom(
            platform_id=platform.id, fs_name="Duplicate.zip"
        )
        is None
    )


def test_get_matching_missing_rom_fs_name_does_not_break_hash_tie(
    platform: Platform,
):
    """When the hashes match two entries, the filename must not pick a third."""
    hashes = {"crc_hash": "aabbccdd", "md5_hash": "md5val", "sha1_hash": "sha1val"}
    _add_missing_rom(platform, "copy_one", **hashes)
    _add_missing_rom(platform, "copy_two", **hashes)
    _add_missing_rom(platform, "Scanned")

    assert (
        db_rom_handler.get_matching_missing_rom(
            platform_id=platform.id,
            crc_hash="aabbccdd",
            md5_hash="md5val",
            sha1_hash="sha1val",
            fs_name="Scanned.zip",
        )
        is None
    )


def test_get_matching_missing_rom_by_fs_name_skips_entry_with_other_hashes(
    platform: Platform,
):
    """Stored hashes that differ prove the namesake held another file."""
    _add_missing_rom(
        platform, "Game", crc_hash="aabbccdd", md5_hash="md5val", sha1_hash="sha1val"
    )

    assert (
        db_rom_handler.get_matching_missing_rom(
            platform_id=platform.id,
            crc_hash="11223344",
            md5_hash="othermd5",
            sha1_hash="othersha1",
            fs_name="Game.zip",
        )
        is None
    )


def test_get_matching_missing_rom_by_fs_name_matches_unhashed_entry(
    platform: Platform,
):
    """An entry stored without hashes can still be claimed by its filename."""
    missing = _add_missing_rom(platform, "Game")

    match = db_rom_handler.get_matching_missing_rom(
        platform_id=platform.id,
        crc_hash="11223344",
        md5_hash="othermd5",
        sha1_hash="othersha1",
        fs_name="Game.zip",
    )

    assert match is not None
    assert match.id == missing.id


def test_get_matching_missing_rom_by_fs_name_skips_entry_with_other_title_id(
    platform: Platform,
):
    """A different stored title id proves the namesake held another game."""
    _add_missing_rom(platform, "Game", title_id="0100AAAA00000000")

    assert (
        db_rom_handler.get_matching_missing_rom(
            platform_id=platform.id, title_id="0100BBBB00000000", fs_name="Game.zip"
        )
        is None
    )


def test_get_matching_missing_rom_ignores_physical_rom(platform: Platform):
    """A physical game flagged missing must not be moved onto a file."""
    make_rom(
        platform, "Physical", fs_extension="", is_physical=True, missing_from_fs=True
    )

    assert (
        db_rom_handler.get_matching_missing_rom(
            platform_id=platform.id, fs_name="Physical"
        )
        is None
    )


def test_claim_missing_rom_succeeds_once(platform: Platform):
    """Two files matching one entry must not both move it."""
    missing = _add_missing_rom(platform, "Contested")

    assert db_rom_handler.claim_missing_rom(missing.id) is True
    assert db_rom_handler.claim_missing_rom(missing.id) is False
    claimed = db_rom_handler.get_rom(missing.id)
    assert claimed is not None
    assert claimed.missing_from_fs is False


def test_claim_missing_rom_rejects_present_rom(platform: Platform):
    present = make_rom(platform, "Present", missing_from_fs=False)

    assert db_rom_handler.claim_missing_rom(present.id) is False


def test_users(admin_user):
    db_user_handler.add_user(
        User(
            username="new_user",
            hashed_password=auth_handler.get_password_hash("new_password"),
        )
    )

    all_users = db_user_handler.get_users()
    assert len(all_users) == 2

    new_user = db_user_handler.get_user_by_username("new_user")
    assert new_user is not None
    assert new_user.username == "new_user"
    assert new_user.role == Role.USER
    assert new_user.enabled

    db_user_handler.update_user(new_user.id, {"role": Role.ADMIN})

    new_user = db_user_handler.get_user(new_user.id)
    assert new_user is not None
    assert new_user.role == Role.ADMIN

    db_user_handler.delete_user(new_user.id)

    all_users = db_user_handler.get_users()
    assert len(all_users) == 1

    with pytest.raises(IntegrityError):
        db_user_handler.add_user(
            User(
                username="test_admin",
                hashed_password=auth_handler.get_password_hash("new_password"),
                role=Role.ADMIN,
            )
        )


def test_saves(save: Save, rom: Rom, platform: Platform, admin_user: User):
    make_save(
        rom,
        admin_user,
        "test_save_2.sav",
        emulator="test_emulator",
        file_path=f"{platform.slug}/saves/test_emulator",
        file_size_bytes=1.0,
    )

    refreshed = db_rom_handler.get_rom(save.attached_rom_id)
    assert refreshed is not None
    assert len(refreshed.saves) == 2

    new_save = db_save_handler.get_save(user_id=admin_user.id, id=save.id)
    assert new_save is not None
    assert new_save.file_name == "test_save.sav"

    db_save_handler.update_save(new_save.id, {"file_name": "test_save_2.sav"})
    new_save = db_save_handler.get_save(user_id=admin_user.id, id=new_save.id)
    assert new_save is not None
    assert new_save.file_name == "test_save_2.sav"

    db_save_handler.delete_save(new_save.id)

    refreshed = db_rom_handler.get_rom(save.attached_rom_id)
    assert refreshed is not None
    assert len(refreshed.saves) == 1


def test_states(state: State, rom: Rom, admin_user: User):
    make_state(rom, admin_user, "test_state_2.state", file_size_bytes=1.0)

    refreshed = db_rom_handler.get_rom(id=state.attached_rom_id)
    assert refreshed is not None
    assert len(refreshed.states) == 2

    new_state = db_state_handler.get_state_by_id(state.id)
    assert new_state is not None
    assert new_state.file_name == "test_state.state"

    db_state_handler.update_state(new_state.id, {"file_name": "test_state_2.state"})
    new_state = db_state_handler.get_state_by_id(new_state.id)
    assert new_state is not None
    assert new_state.file_name == "test_state_2.state"

    db_state_handler.delete_state(id=new_state.id)

    refreshed = db_rom_handler.get_rom(id=state.attached_rom_id)
    assert refreshed is not None
    assert len(refreshed.states) == 1


def test_screenshots(screenshot: Screenshot, rom: Rom, admin_user: User):
    make_screenshot(rom, admin_user, "test_screenshot_2.png", file_size_bytes=1.0)

    refreshed = db_rom_handler.get_rom(screenshot.rom_id)
    assert refreshed is not None
    assert len(refreshed.screenshots) == 2

    # Fetch the original screenshot by its known id; rom.screenshots has no
    # guaranteed order, so indexing into it is nondeterministic across backends.
    new_screenshot = db_screenshot_handler.get_screenshot_by_id(id=screenshot.id)
    assert new_screenshot is not None
    assert new_screenshot.file_name == "test_screenshot.png"

    db_screenshot_handler.update_screenshot(
        new_screenshot.id, {"file_name": "test_screenshot_2.png"}
    )
    new_screenshot = db_screenshot_handler.get_screenshot_by_id(id=new_screenshot.id)
    assert new_screenshot is not None
    assert new_screenshot.file_name == "test_screenshot_2.png"

    db_screenshot_handler.delete_screenshot(id=new_screenshot.id)

    refreshed = db_rom_handler.get_rom(id=screenshot.rom_id)
    assert refreshed is not None
    assert len(refreshed.screenshots) == 1


def test_filter_by_metadata_providers(rom: Rom, platform: Platform):
    # `rom` fixture has no provider ids (unmatched).
    rom_igdb = make_rom(platform, "rom_igdb", igdb_id=1)
    rom_moby = make_rom(platform, "rom_moby", moby_id=2)
    rom_both = make_rom(platform, "rom_both", igdb_id=3, moby_id=4)

    # "any" (OR): matched to at least one of the selected providers.
    any_igdb = db_rom_handler.get_roms_scalar(metadata_providers=["igdb"])
    assert {r.id for r in any_igdb} == {rom_igdb.id, rom_both.id}

    any_either = db_rom_handler.get_roms_scalar(
        metadata_providers=["igdb", "moby"], metadata_providers_logic="any"
    )
    assert {r.id for r in any_either} == {rom_igdb.id, rom_moby.id, rom_both.id}

    # "all" (AND): matched to every selected provider.
    all_both = db_rom_handler.get_roms_scalar(
        metadata_providers=["igdb", "moby"], metadata_providers_logic="all"
    )
    assert {r.id for r in all_both} == {rom_both.id}

    # "none" (NOT): matched to none of the selected providers.
    none_igdb = db_rom_handler.get_roms_scalar(
        metadata_providers=["igdb"], metadata_providers_logic="none"
    )
    assert {r.id for r in none_igdb} == {rom.id, rom_moby.id}


def test_filter_by_metadata_providers_unknown_value_is_ignored(
    rom: Rom, platform: Platform
):
    """Unknown provider slugs are dropped so the filter is a no-op rather than
    raising, keeping a stale bookmark or hand-edited URL from 500-ing."""
    rom_igdb = make_rom(platform, "rom_igdb", igdb_id=1)

    only_unknown = db_rom_handler.get_roms_scalar(metadata_providers=["bogus"])
    assert {r.id for r in only_unknown} == {rom.id, rom_igdb.id}

    known_and_unknown = db_rom_handler.get_roms_scalar(
        metadata_providers=["igdb", "bogus"]
    )
    assert {r.id for r in known_and_unknown} == {rom_igdb.id}


def test_filter_by_tags(rom: Rom, platform: Platform):
    # `rom` fixture has no tags (untagged).
    rom_proto = make_rom(platform, "rom_proto", tags=["Proto"])
    rom_beta = make_rom(platform, "rom_beta", tags=["Beta"])
    rom_both = make_rom(platform, "rom_both", tags=["Proto", "Beta"])

    # "any" (OR): carries at least one of the selected tags.
    any_proto = db_rom_handler.get_roms_scalar(tags=["Proto"])
    assert {r.id for r in any_proto} == {rom_proto.id, rom_both.id}

    any_either = db_rom_handler.get_roms_scalar(
        tags=["Proto", "Beta"], tags_logic="any"
    )
    assert {r.id for r in any_either} == {rom_proto.id, rom_beta.id, rom_both.id}

    # "all" (AND): carries every selected tag.
    all_both = db_rom_handler.get_roms_scalar(tags=["Proto", "Beta"], tags_logic="all")
    assert {r.id for r in all_both} == {rom_both.id}

    # "none" (NOT): carries none of the selected tags.
    none_proto = db_rom_handler.get_roms_scalar(tags=["Proto"], tags_logic="none")
    assert {r.id for r in none_proto} == {rom.id, rom_beta.id}


def test_filter_by_tags_unknown_value_returns_no_matches(rom: Rom, platform: Platform):
    """A tag that no ROM carries simply matches nothing under "any" logic
    (free-form text match), rather than erroring."""
    make_rom(platform, "rom_proto", tags=["Proto"])

    only_unknown = db_rom_handler.get_roms_scalar(tags=["Nonexistent"])
    assert list(only_unknown) == []


def test_get_rom_filters_includes_tags(rom: Rom, platform: Platform):
    make_rom(platform, "rom_proto", tags=["Proto"])
    make_rom(platform, "rom_beta", tags=["Beta", "Demo"])

    filters = db_rom_handler.get_rom_filters(UNRESTRICTED)
    assert filters["tags"] == ["Beta", "Demo", "Proto"]


def test_get_users_filters_by_a_linked_steam_account(
    admin_user: User, viewer_user: User
):
    db_user_handler.update_user(admin_user.id, {"steam_id": "76561197960287930"})

    linked = db_user_handler.get_users(has_steam_id=True)
    unlinked = db_user_handler.get_users(has_steam_id=False)

    assert [user.id for user in linked] == [admin_user.id]
    assert viewer_user.id in {user.id for user in unlinked}
    assert admin_user.id not in {user.id for user in unlinked}


@FILELESS_KINDS
def test_has_file_on_disk_filters_drop_roms_without_a_file(
    rom: Rom, platform: Platform, fileless: dict[str, Any]
):
    without_file = _add_physical_rom(platform, fileless=fileless)

    ids = {
        r.id
        for r in db_rom_handler.get_roms_scalar(
            platform_ids=[platform.id], **HAS_FILE_ON_DISK_FILTERS
        )
    }

    assert rom.id in ids
    assert without_file.id not in ids
