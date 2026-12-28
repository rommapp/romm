"""Only what an admin placed on the server may be named by a local-file address."""

from unittest.mock import AsyncMock, patch

import pytest
from tests.handler.scan_stubs import add_n64_platform, add_rom, run_scan

from handler.metadata import meta_igdb_handler, meta_sgdb_handler
from handler.scan.merge import follow_demozoo_link
from handler.scan.sources import MetadataSource, ScanType, usable_answer

LOCAL_FILE = "file://gba/roms/private.gba"
WEB_COVER = "https://covers.test/a.png"
LOCAL_SOURCES = {MetadataSource.GAMELIST, MetadataSource.LAUNCHBOX}


@pytest.mark.parametrize("source", MetadataSource)
def test_only_the_local_sources_may_name_a_local_file(source: MetadataSource):
    answer = {
        "url_cover": LOCAL_FILE,
        "url_manual": "launchbox-file://Manuals/a.pdf",
        "url_screenshots": [LOCAL_FILE, WEB_COVER],
        "ss_metadata": {
            "box2d_url": f" {LOCAL_FILE.upper()}",
            "box2d_path": "roms/1/1/box2d/box2d.png",
            "box2d_extra_discs": [{"url": LOCAL_FILE, "path": "disc2.png"}],
        },
    }

    usable = usable_answer(source, answer)

    if source in LOCAL_SOURCES:
        assert usable == answer
        return
    assert usable == {
        "url_cover": "",
        "url_manual": "",
        "url_screenshots": [WEB_COVER],
        "ss_metadata": {
            "box2d_url": "",
            "box2d_path": "roms/1/1/box2d/box2d.png",
            "box2d_extra_discs": [{"url": "", "path": "disc2.png"}],
        },
    }


@pytest.mark.parametrize("source", MetadataSource)
def test_no_source_may_give_a_script_as_a_link(source: MetadataSource):
    answer = {"igdb_metadata": {"wiki_url": "\tJavaScript:alert(1)"}}

    assert usable_answer(source, answer) == {"igdb_metadata": {"wiki_url": ""}}


def test_everything_else_in_an_answer_is_kept():
    answer = {
        "name": "file: the game",
        "summary": "javascript: explained",
        "url_cover": WEB_COVER,
        "url_manual": None,
        "igdb_metadata": {"cover_url": "//images.igdb.com/a.png", "rating": 9.5},
    }

    assert usable_answer(MetadataSource.IGDB, answer) == answer


@pytest.mark.parametrize("source", [MetadataSource.IGDB, MetadataSource.SGDB])
async def test_a_scan_keeps_no_local_file_an_online_source_names(
    source: MetadataSource,
):
    platform = add_n64_platform(igdb_id=4)
    rom = add_rom(platform, "Zelda.z64", "Zelda", igdb_id=1, sgdb_id=2)
    igdb: dict[str, object] = {"igdb_id": 1, "name": "Zelda"}
    sgdb: dict[str, object] = {"sgdb_id": 2}
    (igdb if source is MetadataSource.IGDB else sgdb)["url_cover"] = LOCAL_FILE

    with (
        patch.object(meta_igdb_handler, "get_rom_by_id", AsyncMock(return_value=igdb)),
        patch.object(meta_sgdb_handler, "get_rom_by_id", AsyncMock(return_value=sgdb)),
    ):
        scanned = await run_scan(
            platform,
            rom,
            scan_type=ScanType.UPDATE,
            metadata_sources=[MetadataSource.IGDB, MetadataSource.SGDB],
        )

    assert (scanned.igdb_id, scanned.sgdb_id) == (1, 2)
    assert not scanned.url_cover


async def test_a_followed_link_is_held_to_the_same_rule():
    source = MetadataSource.POUET
    handler_roms = {
        MetadataSource.DEMOZOO: {"demozoo_metadata": {"pouet_id": 42}},
        source: {"pouet_id": None},
    }
    followed = AsyncMock(return_value={"pouet_id": 42, "url_cover": LOCAL_FILE})

    await follow_demozoo_link(source, handler_roms, followed, [source])

    assert handler_roms[source] == {"pouet_id": 42, "url_cover": ""}
