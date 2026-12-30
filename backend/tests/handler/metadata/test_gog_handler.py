import json
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException, status

from adapters.services.gog_types import (
    GogCatalogProduct,
    GogGame,
    GogGamesdbRelease,
)
from config.config_manager import MetadataMediaType
from handler.filesystem import fs_resource_handler, fs_rom_handler
from handler.metadata.gog_handler import (
    GOG_HEARTBEAT_PRODUCT_ID,
    GOG_HORIZONTAL_COVER_SIZE,
    GOG_INSTALLER_TITLE_LIMIT,
    GOG_SEARCH_RESULT_LIMIT,
    GOG_VERTICAL_COVER_SIZE,
    GogHandler,
    _slug_starts_installer,
    _split_installer_stem,
    extract_gog_metadata,
)
from models.rom import Rom, RomFile

ROM_DIR = "roms/win/Dungeon Keeper 2 (1999)"
ROM = MagicMock(spec=Rom, id=7, platform_id=3)
INSTALLER = "setup_dungeon_keepertm_2_1.7_alttab_hotfix_(77775).exe"

DUNGEON_KEEPER_2: GogGame = {
    "description": "<p>Evil is <b>good</b>.</p>",
    "_links": {
        "store": {"href": "https://www.gog.com/en/game/dungeon_keeper_2"},
        "boxArtImage": {"href": "https://images.gog-statics.com/box.jpg"},
        "logo": {"href": "https://images.gog-statics.com/logo.png"},
    },
    "_embedded": {
        "product": {
            "id": 1207658934,
            "title": "Dungeon Keeper™ 2",
            "globalReleaseDate": "1999-06-30T00:00:00+02:00",
        },
        "productType": "GAME",
        "developers": [{"name": "Bullfrog"}],
        "publisher": {"name": "Electronic Arts"},
        "tags": [
            {"id": 1, "name": "Strategy", "slug": "strategy"},
            {"id": 2, "name": "Fantasy", "slug": "fantasy"},
        ],
        "features": [
            {"id": "single", "name": "Single-player"},
            {"id": "multi", "name": "Multi-player"},
            {"id": "galaxy_multiplayer", "name": "Multi-player"},
            {"id": "cloud_saves", "name": "Cloud saves"},
        ],
        "series": {"id": 5, "name": "Dungeon Keeper"},
        "esrbRating": {"category": {"id": 15, "name": "Teen"}},
        "pegiRating": {"ageRating": 16},
        "uskRating": None,
        "videos": [
            {"provider": "vimeo", "videoId": "76979871"},
            {"provider": "youtube", "videoId": "CXRVmtkX7Pc"},
        ],
        "screenshots": [
            {
                "_links": {
                    "self": {
                        "href": "https://images.gog-statics.com/shot_{formatter}.jpg",
                        "templated": True,
                    }
                }
            }
        ],
    },
}


def _product(product_id: str, title: str, slug: str) -> GogCatalogProduct:
    return {
        "id": product_id,
        "slug": slug,
        "title": title,
        "productType": "game",
        "coverVertical": f"https://images.gog-statics.com/{slug}_v.jpg",
        "coverHorizontal": f"https://images.gog-statics.com/{slug}_h.png",
    }


DK2_PRODUCT = _product("1207658934", "Dungeon Keeper™ 2", "dungeon_keeper_2")


def _handler(
    products: list[GogCatalogProduct] | None = None,
    game: GogGame | None = DUNGEON_KEEPER_2,
    release: GogGamesdbRelease | None = None,
) -> tuple[GogHandler, MagicMock]:
    handler = GogHandler()
    service = MagicMock()
    service.search_products = AsyncMock(return_value=products or [])
    service.get_game = AsyncMock(return_value=game)
    service.get_gamesdb_release = AsyncMock(return_value=release)
    handler.gog_service = service
    return handler, service


def _rom_file(file_name: str, file_path: str = ROM_DIR) -> RomFile:
    return RomFile(file_name=file_name, file_path=file_path)


@pytest.fixture(autouse=True)
def gog_enabled():
    """Enable GOG by default; the tests for a disabled GOG override this."""
    with patch("handler.metadata.gog_handler.GOG_API_ENABLED", True):
        yield


@pytest.fixture
def library(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(fs_rom_handler, "base_path", str(tmp_path))
    return tmp_path


class TestSlugStartsInstaller:
    @pytest.mark.parametrize(
        ("slug", "stem"),
        [
            ("la_mulana", "la-mulana_2.1.0.12"),
            ("ys_ii", "ys_ii_2022-01-03_(52678)"),
            ("xcom_enemy_unknown", "xcom_enemy_unknown_401776_(19762)"),
            (
                "the_witcher_3_wild_hunt_game_of_the_year_edition",
                "the_witcher_3_wild_hunt_-_game_of_the_year_edition_5.00c_(94232)",
            ),
            ("hollow_knight", "hollow_knight"),
            ("dungeon_keeper_2", "dungeon_keeper_2_enUS_1_7_"),
            ("teenagent", "teenagent_plPL_gog_4_35100"),
            ("into_the_breach", "into_the_breach_zhHans_1_2_93b_"),
            ("planescape_torment", "planescape_torment_en_2.0.0.14"),
            (
                "the_witcher_enhanced_edition",
                "the_witcher__enhanced_edition_english_2_3a",
            ),
            ("crosscode", "crosscode_enUS"),
            ("ftl_advanced_edition", "ftl_advanced_edition_1_6_12_2_35269"),
            ("terraria", "terraria_v1_4_6_2_95705"),
            ("devils_kiss", "devil_s_kiss_1_0_12345"),
            ("bastion", "bastion_1_0_1747_initial_test_33876"),
            (
                "baldurs_gate_enhanced_edition",
                "baldur_s_gate_enhanced_edition_2_7_3_0_s_91867",
            ),
            (
                "jill_of_the_jungle_the_complete_trilogy",
                "jill_of_the_jungle_the_complete_trilogy_gog_1_24778",
            ),
        ],
    )
    def test_matches_a_slug_followed_by_a_version(self, slug: str, stem: str):
        assert _slug_starts_installer(slug, stem)

    @pytest.mark.parametrize(
        ("slug", "stem"),
        [
            pytest.param("la_mulana_2", "la-mulana_2.1.0.12", id="sequel"),
            pytest.param("crysis", "crysis_wars_2.0.0.3", id="longer title"),
            pytest.param("fallout", "fallout_3_1.7.0.3_(12034)", id="numbered title"),
            pytest.param("", "fallout_3_1.7.0.3", id="empty slug"),
            pytest.param("syberia", "syberia_2_en_1_0_0_gog_15710", id="pkg sequel"),
            pytest.param(
                "crosscode", "crosscode__a_new_home_enUS_1_4_2_3_", id="pkg DLC"
            ),
            pytest.param("xenonauts", "xenonauts_enUS_extras", id="pkg no version"),
            pytest.param(
                "anno", "anno_1404_gold_edition_2.01.5010_(1234)", id="year in title"
            ),
        ],
    )
    def test_rejects_a_slug_that_names_another_game(self, slug: str, stem: str):
        assert not _slug_starts_installer(slug, stem)


class TestSplitInstallerStem:
    @pytest.mark.parametrize(
        ("stem", "title"),
        [
            ("la-mulana_2.1.0.12", "la mulana"),
            ("anno_1404_gold_edition_2.01.5010_(1234)", "anno 1404 gold edition"),
            ("cyberpunk_2077_2.1_(70000)", "cyberpunk 2077"),
            ("syberia_2_en_1_0_0_gog_15710", "syberia 2"),
            ("dungeon_keepertm_2_1.7_(77775)", "dungeon keeper 2"),
            ("ftl_advanced_edition_1_6_12_2_35269", "ftl advanced edition"),
            ("terraria_v1.4.5.6_(89298)", "terraria"),
            ("crysis_remastered_rc2_(82938)", "crysis remastered"),
            (
                "warhammer_40000_rogue_trader_windows_1.4.1.231_release_(84253)",
                "warhammer 40000 rogue trader",
            ),
            ("parkitect_version_1.12b3_(64bit)_(86529)", "parkitect"),
            (
                "baldurs_gate_3_release_-_v4.1.1.6995620_-_patch_patch8_hotfix6_(64bit)_(86423)",
                "baldurs gate 3",
            ),
            (
                "wonder_boy_the_dragon_s_trap_1_03f_12345",
                "wonder boy the dragons trap",
            ),
        ],
    )
    def test_cuts_the_slug_at_its_version(self, stem: str, title: str):
        assert _split_installer_stem(stem) == (title, True)

    @pytest.mark.parametrize("stem", ["hollow_knight", "dungeon_keeper_2_1_7"])
    def test_keeps_a_stem_without_a_clear_version(self, stem: str):
        assert _split_installer_stem(stem) == (stem.replace("_", " "), False)


class TestPickProduct:
    @pytest.mark.parametrize(
        ("title", "store_title"),
        [
            ("Beneath a Steel Sky", "Beneath a Steel Sky (1994)"),
            ("Fantasy General (German)", "Fantasy General"),
            ("Syberia 2", "Syberia II"),
            ("Ultima™ 9 - Ascension", "Ultima™ IX: Ascension"),
            ("Alan Wake American Nightmare", "Alan Wake's American Nightmare"),
            ("Zeus and Poseidon", "Zeus + Poseidon (Acropolis)"),
            ("Jotun", "Jotun: Valhalla Edition"),
            ("Ultima IV™", "Ultima™ IV: Quest of the Avatar"),
            ("Demon Stone", "Forgotten Realms: Demon Stone"),
        ],
    )
    def test_matches_a_store_title_written_another_way(
        self, title: str, store_title: str
    ):
        product = _product("1", store_title, "unrelated_slug")

        assert GogHandler()._pick_product(title, "no_slug_1_0", [product]) == product

    def test_prefers_the_exact_title_over_a_looser_one(self):
        doom_1993 = _product("1", "DOOM (1993)", "doom_1993")
        doom = _product("2", "DOOM", "doom_2016")

        picked = GogHandler()._pick_product("DOOM", "no_slug_1_0", [doom_1993, doom])

        assert picked == doom

    def test_rejects_a_series_shared_by_two_products(self):
        products = [
            _product("1", "Fallout: New Vegas", "fallout_new_vegas"),
            _product("2", "Fallout: A Post Nuclear Role Playing Game", "fallout"),
        ]

        assert GogHandler()._pick_product("Fallout", "no_slug_1_0", products) is None

    def test_keeps_numerals_that_name_another_game(self):
        product = _product("1", "Syberia II", "syberia_2")

        assert GogHandler()._pick_product("Syberia", "no_slug_1_0", [product]) is None


class TestExtractMetadata:
    def test_shapes_shared_keys(self):
        metadata = extract_gog_metadata(DUNGEON_KEEPER_2)

        assert metadata == {
            # The calendar day GOG names, though its offset puts it a day earlier in UTC.
            "first_release_date": 930700800,
            "genres": ["Strategy", "Fantasy"],
            "franchises": ["Dungeon Keeper"],
            "developers": ["Bullfrog"],
            "publishers": ["Electronic Arts"],
            "companies": ["Bullfrog", "Electronic Arts"],
            "game_modes": ["Single player", "Multiplayer"],
            "features": [
                "Single-player",
                "Multi-player",
                "Multi-player",
                "Cloud saves",
            ],
            "age_ratings": [
                {"category": "ESRB", "rating": "T"},
                {"category": "PEGI", "rating": "16"},
            ],
            "youtube_video_id": "CXRVmtkX7Pc",
            "store_url": "https://www.gog.com/en/game/dungeon_keeper_2",
            "logo_url": "https://images.gog-statics.com/logo.png",
        }

    def test_skips_missing_values(self):
        game: GogGame = {
            "_links": {},
            "_embedded": {
                "product": {"id": 1, "title": "Bare", "globalReleaseDate": None},
                "productType": "GAME",
                "series": None,
                "esrbRating": {"category": {"id": 0, "name": "Rating Pending"}},
            },
        }

        assert extract_gog_metadata(game) == {}


async def test_get_rom_returns_empty_when_disabled(library: Path):
    handler, service = _handler([DK2_PRODUCT])

    with patch("handler.metadata.gog_handler.GOG_API_ENABLED", False):
        rom = await handler.get_rom(
            ROM, "Dungeon Keeper 2 (1999)", [_rom_file(INSTALLER)]
        )

    assert rom == {"gog_id": None}
    service.search_products.assert_not_awaited()


async def test_get_rom_builds_the_rom_from_the_product(library: Path):
    handler, service = _handler([DK2_PRODUCT])

    rom = await handler.get_rom(ROM, "Dungeon Keeper 2 (1999)", [_rom_file(INSTALLER)])

    service.search_products.assert_awaited_once_with("Dungeon Keeper 2")
    service.get_game.assert_awaited_once_with(1207658934)
    assert rom["gog_id"] == 1207658934
    assert rom.get("name") == "Dungeon Keeper 2"
    assert rom.get("summary") == "Evil is good."
    assert rom.get("url_cover") == "https://images.gog-statics.com/box.jpg"
    assert rom.get("url_screenshots") == ["https://images.gog-statics.com/shot.jpg"]
    assert rom.get("gog_metadata", {}).get("genres") == ["Strategy", "Fantasy"]


async def test_get_rom_honours_the_filename_tag(library: Path):
    handler, service = _handler()

    rom = await handler.get_rom(ROM, "Dungeon Keeper 2 (gog-1207658934)", [])

    service.get_game.assert_awaited_once_with(1207658934)
    service.search_products.assert_not_awaited()
    assert rom["gog_id"] == 1207658934


async def test_get_rom_reads_the_id_of_an_installed_game(library: Path):
    handler, service = _handler()
    files = [
        _rom_file("goggame-1207658934.info"),
        _rom_file("goggame-1.info", f"{ROM_DIR}/dlc"),
        _rom_file("DKII.exe"),
    ]

    rom = await handler.get_rom(ROM, "Dungeon Keeper 2 (1999)", files)

    service.get_game.assert_awaited_once_with(1207658934)
    assert rom["gog_id"] == 1207658934


def _write_info(library: Path, game_id: int, root_game_id: int) -> RomFile:
    folder = library / ROM_DIR
    folder.mkdir(parents=True, exist_ok=True)
    file_name = f"goggame-{game_id}.info"
    (folder / file_name).write_text(
        json.dumps({"gameId": str(game_id), "rootGameId": str(root_game_id)})
    )
    return _rom_file(file_name)


async def test_get_rom_reads_the_base_game_among_installed_dlc(library: Path):
    handler, service = _handler()
    files = [
        _write_info(library, 1207658934, 1207658934),
        _write_info(library, 1, 1207658934),
    ]

    await handler.get_rom(ROM, "Dungeon Keeper 2 (1999)", files)

    service.get_game.assert_awaited_once_with(1207658934)


async def test_get_rom_takes_the_smallest_id_when_no_info_names_the_root(
    library: Path,
):
    handler, service = _handler()
    files = [_rom_file("goggame-1207658934.info"), _rom_file("goggame-1.info")]

    await handler.get_rom(ROM, "Dungeon Keeper 2 (1999)", files)

    service.get_game.assert_awaited_once_with(1)


async def test_get_rom_skips_folders_without_an_installer(library: Path):
    handler, service = _handler([DK2_PRODUCT])

    rom = await handler.get_rom(
        ROM, "Rayman Redemption (2020).zip", [_rom_file("Rayman Redemption (2020).zip")]
    )

    assert rom == {"gog_id": None}
    service.search_products.assert_not_awaited()


async def test_get_rom_skips_dlc_installers_below_the_game(library: Path):
    soundtrack = _product(
        "1", "Dungeon Keeper 2 - Soundtrack", "dungeon_keeper_2_soundtrack"
    )
    handler, service = _handler([soundtrack])
    dlc = _rom_file(
        "setup_dungeon_keeper_2_soundtrack_1.0_(1).exe", f"{ROM_DIR}/dlc/Soundtrack"
    )

    rom = await handler.get_rom(ROM, "DK2", [dlc, _rom_file(INSTALLER)])

    assert rom == {"gog_id": None}
    service.get_game.assert_not_awaited()


async def test_get_rom_finds_an_installer_below_other_scripts(library: Path):
    handler, service = _handler([DK2_PRODUCT])
    script = _rom_file("install.sh")
    installer = _rom_file(INSTALLER, f"{ROM_DIR}/installers")

    rom = await handler.get_rom(ROM, "Dungeon Keeper 2 (1999)", [script, installer])

    service.search_products.assert_awaited_once_with("Dungeon Keeper 2")
    assert rom["gog_id"] == 1207658934


async def test_get_rom_reads_one_of_two_installers_sharing_a_name(library: Path):
    handler, service = _handler([DK2_PRODUCT])
    english = _rom_file(INSTALLER, f"{ROM_DIR}/en")
    german = _rom_file(INSTALLER, f"{ROM_DIR}/de")

    rom = await handler.get_rom(ROM, "Dungeon Keeper 2 (1999)", [english, german])

    assert rom["gog_id"] == 1207658934


async def test_get_rom_matches_the_slug_the_installer_is_named_after(library: Path):
    renamed = _product("1207658934", "Dungeon Keeper Gold", "dungeon_keeper_2")
    handler, service = _handler([renamed])
    installer = _rom_file("setup_dungeon_keeper_2_1.7_(77775).exe")

    rom = await handler.get_rom(ROM, "Dungeon Keeper 2 (1999)", [installer])

    assert rom["gog_id"] == 1207658934


async def test_get_rom_matches_another_edition_of_the_title(library: Path):
    goty = _product("1454315831", "Fallout 3: Game of the Year Edition", "fallout_3")
    handler, service = _handler([goty])
    installer = _rom_file("setup_fallout3_1.7.0.3_(12034).exe")

    await handler.get_rom(ROM, "Fallout 3 (2008)", [installer])

    service.get_game.assert_awaited_once_with(1454315831)


async def test_get_rom_matches_a_title_without_its_apostrophe(library: Path):
    dogma = _product("1207659065", "Dragon's Dogma: Dark Arisen", "dragons_dogma")
    handler, service = _handler([dogma])
    installer = _rom_file("setup_ddda_1.0.0.18_(12573).exe")

    await handler.get_rom(ROM, "Dragons Dogma - Dark Arisen (2013)", [installer])

    service.get_game.assert_awaited_once_with(1207659065)


async def test_get_rom_rejects_a_sequel(library: Path):
    sequel = _product("1940915063", "Darkest Dungeon® II", "darkest_dungeon_ii")
    handler, service = _handler([sequel])
    installer = _rom_file("setup_darkest_dungeon_26186a_(58812).exe")

    rom = await handler.get_rom(ROM, "Darkest Dungeon (2016)", [installer])

    assert rom == {"gog_id": None}
    service.get_game.assert_not_awaited()


async def test_get_rom_searches_a_linux_installer_by_folder_name(library: Path):
    handler, service = _handler([DK2_PRODUCT])
    installer = _rom_file("gog_dungeon_keeper_2_2.0.0.1.sh")

    rom = await handler.get_rom(ROM, "Dungeon Keeper 2 (1999)", [installer])

    service.search_products.assert_awaited_once_with("Dungeon Keeper 2")
    assert rom["gog_id"] == 1207658934


@pytest.mark.parametrize(
    "file_name",
    [
        "dungeon_keeper_2_1_7.sh",
        "dungeon_keeper_2.pkg",
        "dlc_dungeon_keeper_2_enUS_1_7_.pkg",
    ],
    ids=["script without a build", "package without a version", "macOS DLC"],
)
async def test_get_rom_skips_installers_not_named_like_gogs(
    library: Path, file_name: str
):
    handler, service = _handler([DK2_PRODUCT])

    rom = await handler.get_rom(ROM, "Dungeon Keeper 2 (1999)", [_rom_file(file_name)])

    assert rom == {"gog_id": None}
    service.search_products.assert_not_awaited()


async def test_get_rom_searches_a_macos_disk_image_by_folder_name(library: Path):
    handler, service = _handler([DK2_PRODUCT])
    disk_image = _rom_file("dungeon_keeper_2_2.0.0.4.dmg")

    rom = await handler.get_rom(ROM, "Dungeon Keeper 2 (1999)", [disk_image])

    service.search_products.assert_awaited_once_with("Dungeon Keeper 2")
    assert rom["gog_id"] == 1207658934


async def test_get_rom_skips_disk_images_not_named_like_gogs(library: Path):
    handler, service = _handler([DK2_PRODUCT])
    disk_image = _rom_file("Dungeon Keeper 2.dmg")

    rom = await handler.get_rom(ROM, "Dungeon Keeper 2 (1999)", [disk_image])

    assert rom == {"gog_id": None}
    service.search_products.assert_not_awaited()


async def test_get_rom_skips_language_patches(library: Path):
    czech = _product(
        "1",
        "Dungeon Keeper 2 Czech Language Patch",
        "dungeon_keeper_2_czech_language_patch",
    )
    handler, service = _handler([czech])
    patch_file = _rom_file("setup_dungeon_keeper_2_czech_language_patch_1.7.exe")

    rom = await handler.get_rom(ROM, "DK2", [patch_file, _rom_file(INSTALLER)])

    assert rom == {"gog_id": None}
    service.get_game.assert_not_awaited()


async def test_get_rom_checks_every_installer_against_the_results(library: Path):
    witcher = _product(
        "1495134320",
        "The Witcher 3: Wild Hunt - Game of the Year Edition",
        "the_witcher_3_wild_hunt_game_of_the_year_edition",
    )
    handler, service = _handler([witcher])
    dlc = _rom_file("setup_the_witcher_3_wild_hunt_-_blood_and_wine_1.0.exe")
    game = _rom_file(
        "setup_the_witcher_3_wild_hunt_-_game_of_the_year_edition_4.04.exe"
    )

    await handler.get_rom(ROM, "TW3", [dlc, game])

    service.get_game.assert_awaited_once_with(1495134320)


async def test_get_rom_searches_each_title_once(library: Path):
    handler, service = _handler()

    rom = await handler.get_rom(
        ROM, "Dungeon Keeper ~ Dungeon Keeper 2 (1999)", [_rom_file(INSTALLER)]
    )

    assert [call.args[0] for call in service.search_products.await_args_list] == [
        "Dungeon Keeper ~ Dungeon Keeper 2",
        "Dungeon Keeper",
        "Dungeon Keeper 2",
    ]
    assert rom == {"gog_id": None}


def _search_only(service: MagicMock, term: str, product: GogCatalogProduct) -> None:
    """Have the catalog return `product` for `term` and nothing for other searches."""

    async def search(searched: str) -> list[GogCatalogProduct]:
        return [product] if searched == term else []

    service.search_products.side_effect = search


@pytest.mark.parametrize(
    ("file_name", "term"),
    [
        ("setup_dungeon_keeper_2_1.7_(77775).exe", "dungeon keeper 2"),
        ("dungeon_keeper_2_enUS_1_7_.pkg", "dungeon keeper 2"),
        # The 2 reads as part of the version, so the search drops it.
        ("dungeon_keeper_2_1_7_77777.sh", "dungeon keeper"),
    ],
    ids=["Windows", "macOS package", "newer Linux"],
)
async def test_get_rom_searches_the_slug_when_the_folder_name_finds_nothing(
    library: Path, file_name: str, term: str
):
    handler, service = _handler()
    _search_only(service, term, DK2_PRODUCT)

    rom = await handler.get_rom(ROM, "DK2", [_rom_file(file_name)])

    assert rom["gog_id"] == 1207658934


@pytest.mark.parametrize("folder", ["dungeon_keeper_2", "Dungeon-Keeper-2"])
async def test_get_rom_searches_the_slug_of_a_folder_named_with_separators(
    library: Path, folder: str
):
    """The catalog finds "dungeon keeper 2" but not "dungeon_keeper_2"."""
    handler, service = _handler()
    _search_only(service, "dungeon keeper 2", DK2_PRODUCT)

    rom = await handler.get_rom(
        ROM, folder, [_rom_file("setup_dungeon_keeper_2_1.7_(77775).exe")]
    )

    assert rom["gog_id"] == 1207658934


async def test_get_rom_searches_the_slug_without_its_edition(library: Path):
    witcher = _product(
        "1495134320",
        "The Witcher 3: Wild Hunt - Remastered",
        "the_witcher_3_wild_hunt_game_of_the_year_edition",
    )
    handler, service = _handler()
    _search_only(service, "witcher 3 wild hunt", witcher)
    installer = _rom_file(
        "setup_the_witcher_3_wild_hunt_-_game_of_the_year_edition_4.04.exe"
    )

    await handler.get_rom(ROM, "TW3", [installer])

    service.get_game.assert_awaited_once_with(1495134320)


@pytest.mark.parametrize(
    ("file_name", "product"),
    [
        (
            "icewind_dale_1.0.0.11.dmg",
            _product(
                "1", "Icewind Dale: Enhanced Edition", "icewind_dale_enhanced_edition"
            ),
        ),
        (
            "setup_pharaoh_gold_2.1.0.15.exe",
            _product("2", "Pharaoh™: A New Era", "pharaoh_a_new_era"),
        ),
    ],
    ids=["enhanced edition", "remake with a subtitle"],
)
async def test_get_rom_rejects_a_remake_of_the_installers_game(
    library: Path, file_name: str, product: GogCatalogProduct
):
    handler, service = _handler([product])

    rom = await handler.get_rom(ROM, "game001", [_rom_file(file_name)])

    assert rom == {"gog_id": None}
    service.get_game.assert_not_awaited()


async def test_get_rom_matches_an_unmarked_installer_by_its_title(library: Path):
    ftl = _product("1207659102", "FTL: Advanced Edition", "faster_than_light")
    handler, service = _handler([ftl])

    await handler.get_rom(
        ROM, "FTL", [_rom_file("ftl_advanced_edition_1_6_12_2_35269.sh")]
    )

    service.get_game.assert_awaited_once_with(1207659102)


async def test_get_rom_ignores_the_folder_title_for_an_unmarked_installer(
    library: Path,
):
    handler, service = _handler([DK2_PRODUCT])

    rom = await handler.get_rom(
        ROM, "Dungeon Keeper 2 (1999)", [_rom_file("widescreen_fix_1.2.sh")]
    )

    assert rom == {"gog_id": None}
    service.get_game.assert_not_awaited()


@pytest.mark.parametrize(
    "file_name",
    ["gog_dungeon_keeper_2_15710.sh", "setup_dungeon_keeper_2_15710.exe"],
    ids=["Linux", "Windows"],
)
async def test_get_rom_prefers_the_slug_to_a_title_cut_before_its_sequel_number(
    library: Path, file_name: str
):
    original = _product("1", "Dungeon Keeper", "dungeon_keeper")
    handler, service = _handler()

    async def search(term: str) -> list[GogCatalogProduct]:
        return [original, DK2_PRODUCT] if term == "dungeon keeper" else []

    service.search_products.side_effect = search

    await handler.get_rom(ROM, "Keeper", [_rom_file(file_name)])

    service.get_game.assert_awaited_once_with(1207658934)


@pytest.mark.parametrize(
    "file_name",
    ["darkest_dungeon_2_1_0_12345.sh", "gog_darkest_dungeon_2_12345.sh"],
    ids=["unmarked", "marked"],
)
@pytest.mark.parametrize("folder", ["Darkest Dungeon II (2023)", "DD2"])
async def test_get_rom_rejects_the_original_for_a_sequels_folder(
    library: Path, folder: str, file_name: str
):
    original = _product("1", "Darkest Dungeon®", "darkest_dungeon")
    handler, service = _handler([original])

    rom = await handler.get_rom(ROM, folder, [_rom_file(file_name)])

    assert rom == {"gog_id": None}
    service.get_game.assert_not_awaited()


@pytest.mark.parametrize("name", ["Stellaris", "stellaris_3_12_5_78675.sh"])
async def test_get_rom_matches_a_version_that_starts_like_a_sequel(
    library: Path, name: str
):
    handler, service = _handler([_product("9", "Stellaris", "stellaris")])

    await handler.get_rom(ROM, name, [_rom_file("stellaris_3_12_5_78675.sh")])

    service.get_game.assert_awaited_once_with(9)


async def test_get_rom_caps_the_installer_titles_it_searches(library: Path):
    handler, service = _handler()
    installers = [
        _rom_file(f"setup_{chr(97 + index)}_tool_1.2.exe")
        for index in range(GOG_INSTALLER_TITLE_LIMIT + 5)
    ]

    await handler.get_rom(ROM, "Tools", installers)

    # The folder's own title is searched as well.
    assert service.search_products.await_count == GOG_INSTALLER_TITLE_LIMIT + 1


async def test_get_rom_prefers_an_installer_marked_as_gogs(library: Path):
    handler, service = _handler([DK2_PRODUCT])
    script = _rom_file("widescreen_fix_1.2.sh")
    installer = _rom_file(INSTALLER, f"{ROM_DIR}/installers")

    rom = await handler.get_rom(ROM, "Dungeon Keeper 2 (1999)", [script, installer])

    assert rom["gog_id"] == 1207658934


async def test_get_rom_raises_when_gog_is_down(library: Path):
    handler, service = _handler()
    service.search_products.side_effect = HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE
    )

    with pytest.raises(HTTPException):
        await handler.get_rom(ROM, "Dungeon Keeper 2 (1999)", [_rom_file(INSTALLER)])


async def test_get_rom_by_id_missing_product():
    handler, _ = _handler(game=None)

    assert await handler.get_rom_by_id(ROM, 999) == {"gog_id": None}


async def test_get_rom_by_id_without_artwork():
    game: GogGame = {
        "_links": {},
        "_embedded": {
            "product": {"id": 1, "title": "Fallout Classic"},
            "productType": "GAME",
        },
    }
    handler, _ = _handler(game=game)

    rom = await handler.get_rom_by_id(ROM, 1)

    assert "url_cover" not in rom
    assert "summary" not in rom
    assert rom.get("url_screenshots") == []


async def test_heartbeat_reports_reachability():
    handler, service = _handler()

    assert await handler.heartbeat()
    service.get_game.assert_awaited_once_with(GOG_HEARTBEAT_PRODUCT_ID)

    service.get_game.return_value = None
    assert not await handler.heartbeat()


async def test_heartbeat_false_when_disabled():
    handler, _ = _handler()

    with patch("handler.metadata.gog_handler.GOG_API_ENABLED", False):
        assert not await handler.heartbeat()


async def test_get_matched_roms_by_name_lists_candidates():
    handler, service = _handler([DK2_PRODUCT])

    roms = await handler.get_matched_roms_by_name("dungeon keeper", "win")

    service.search_products.assert_awaited_once_with(
        "dungeon keeper", limit=GOG_SEARCH_RESULT_LIMIT
    )
    assert roms == [
        {
            "gog_id": 1207658934,
            "name": "Dungeon Keeper 2",
            "url_cover": "https://images.gog-statics.com/dungeon_keeper_2_v.jpg",
        }
    ]


async def test_get_matched_roms_by_name_returns_empty_when_disabled():
    handler, service = _handler([DK2_PRODUCT])

    with patch("handler.metadata.gog_handler.GOG_API_ENABLED", False):
        assert await handler.get_matched_roms_by_name("dungeon keeper", "win") == []
    service.search_products.assert_not_awaited()


async def test_manual_match_skips_non_pc_platforms():
    handler, service = _handler([DK2_PRODUCT])

    assert await handler.get_matched_roms_by_name("dungeon keeper", "n64") == []
    assert (await handler.get_matched_rom_by_id(1207658934, "n64"))["gog_id"] is None
    service.search_products.assert_not_awaited()
    service.get_game.assert_not_awaited()


async def test_get_matched_rom_by_id_returns_the_product():
    handler, _ = _handler()

    rom = await handler.get_matched_rom_by_id(1207658934, "win")

    assert rom["gog_id"] == 1207658934


async def test_get_details_offers_both_covers_per_product():
    bare = _product("1", "Bare", "bare")
    del bare["coverVertical"], bare["coverHorizontal"]
    handler, _ = _handler([DK2_PRODUCT, bare])

    results = await handler.get_details("dungeon keeper")

    assert [result["name"] for result in results] == ["Dungeon Keeper 2"]
    assert [
        (resource["url"], resource["width"], resource["height"])
        for resource in results[0]["resources"]
    ] == [
        (
            "https://images.gog-statics.com/dungeon_keeper_2_v.jpg",
            *GOG_VERTICAL_COVER_SIZE,
        ),
        (
            "https://images.gog-statics.com/dungeon_keeper_2_h.png",
            *GOG_HORIZONTAL_COVER_SIZE,
        ),
    ]


async def test_get_details_returns_empty_when_disabled():
    handler, service = _handler([DK2_PRODUCT])

    with patch("handler.metadata.gog_handler.GOG_API_ENABLED", False):
        assert await handler.get_details("dungeon keeper") == []
    service.search_products.assert_not_awaited()


def _dlc(product_id: int, title: str, *, installable: bool) -> GogGame:
    return {
        "_links": {
            "store": {"href": f"https://www.gog.com/en/game/dlc_{product_id}"},
            "boxArtImage": {"href": f"https://images.gog-statics.com/{product_id}.jpg"},
        },
        "_embedded": {
            "product": {"id": product_id, "title": title, "isInstallable": installable},
            "productType": "DLC",
        },
    }


EXPANSION = _dlc(11, "Dungeon Keeper™ 2 - Expansion", installable=True)
BUILT_IN_EXPANSION = _dlc(12, "Dungeon Keeper 2 - Free Update", installable=False)
SOUNDTRACK = _dlc(13, "Dungeon Keeper 2 Soundtrack", installable=False)
DK2_WITH_DLCS: GogGame = {
    **DUNGEON_KEEPER_2,
    "_links": {
        **DUNGEON_KEEPER_2["_links"],
        "isRequiredByGames": [
            {"href": f"https://api.gog.com/v2/games/{dlc_id}?locale=en-US"}
            for dlc_id in (11, 12, 13)
        ],
    },
}


def _dlc_handler(release: GogGamesdbRelease | None) -> GogHandler:
    handler, service = _handler(game=DK2_WITH_DLCS, release=release)
    games = {
        game["_embedded"]["product"]["id"]: game
        for game in (DK2_WITH_DLCS, EXPANSION, BUILT_IN_EXPANSION, SOUNDTRACK)
    }
    service.get_game = AsyncMock(side_effect=games.get)
    return handler


async def test_get_rom_by_id_prefers_the_gamesdb_summary():
    release: GogGamesdbRelease = {
        "summary": {"*": "Be the evil.\r\n \r\nRule the underworld."},
        "game": {"summary": {"*": "The game's blurb."}},
    }
    handler, _ = _handler(release=release)

    rom = await handler.get_rom_by_id(ROM, 1207658934)

    assert rom.get("summary") == "Be the evil.\n\nRule the underworld."


async def test_get_rom_by_id_takes_the_game_summary_when_the_release_has_none():
    release: GogGamesdbRelease = {
        "summary": None,
        "game": {"summary": {"*": "The game's blurb."}},
    }
    handler, _ = _handler(release=release)

    rom = await handler.get_rom_by_id(ROM, 1207658934)

    assert rom.get("summary") == "The game's blurb."


async def test_get_rom_by_id_reads_the_gamesdb_critic_score():
    handler, _ = _handler(release={"game": {"aggregated_rating": 91.25}})

    rom = await handler.get_rom_by_id(ROM, 1207658934)

    assert rom.get("gog_metadata", {}).get("total_rating") == 91.25


async def test_get_rom_by_id_lists_the_dlcs_gamesdb_counts_as_content():
    release: GogGamesdbRelease = {
        "dlcs": [
            {"platform_id": "gog", "external_id": "11"},
            {"platform_id": "gog", "external_id": "12"},
            {"platform_id": "gog", "external_id": "99"},
            {"platform_id": "steam", "external_id": "13"},
        ]
    }

    rom = await _dlc_handler(release).get_rom_by_id(ROM, 1207658934)

    assert rom.get("gog_metadata", {}).get("dlcs") == [
        {
            "id": 11,
            "name": "Dungeon Keeper 2 - Expansion",
            "slug": "dlc_11",
            "type": "dlc",
            "cover_url": "https://images.gog-statics.com/11.jpg",
        },
        {
            "id": 12,
            "name": "Dungeon Keeper 2 - Free Update",
            "slug": "dlc_12",
            "type": "dlc",
            "cover_url": "https://images.gog-statics.com/12.jpg",
        },
    ]


async def test_get_rom_by_id_lists_installable_dlcs_without_gamesdb():
    rom = await _dlc_handler(release=None).get_rom_by_id(ROM, 1207658934)

    dlcs = rom.get("gog_metadata", {}).get("dlcs", [])
    assert [dlc["id"] for dlc in dlcs] == [11]


async def test_get_rom_by_id_has_no_dlcs_when_gamesdb_lists_none():
    rom = await _dlc_handler(release={"dlcs": []}).get_rom_by_id(ROM, 1207658934)

    assert "dlcs" not in rom.get("gog_metadata", {})


@pytest.mark.parametrize("release", [{}, {"dlcs": None}])
async def test_get_rom_by_id_lists_installable_dlcs_when_gamesdb_omits_them(
    release: GogGamesdbRelease,
):
    rom = await _dlc_handler(release=release).get_rom_by_id(ROM, 1207658934)

    dlcs = rom.get("gog_metadata", {}).get("dlcs", [])
    assert [dlc["id"] for dlc in dlcs] == [11]


async def test_get_rom_by_id_reads_a_release_without_a_game():
    release = cast(GogGamesdbRelease, {"summary": None, "game": None})
    handler, _ = _handler(release=release)

    rom = await handler.get_rom_by_id(ROM, 1207658934)

    assert rom["gog_id"] == 1207658934
    assert "total_rating" not in rom.get("gog_metadata", {})


async def test_get_matched_rom_by_id_fetches_no_dlcs():
    handler = _dlc_handler(release=None)

    rom = await handler.get_matched_rom_by_id(1207658934, "win")

    assert "dlcs" not in rom.get("gog_metadata", {})


@pytest.mark.parametrize(
    ("media_types", "records_path"),
    [
        ([MetadataMediaType.LOGO], True),
        ([MetadataMediaType.SCREENSHOT], False),
    ],
)
async def test_get_rom_by_id_records_the_logo_when_logos_are_wanted(
    media_types: list[MetadataMediaType], records_path: bool
):
    handler, _ = _handler()

    with patch(
        "handler.metadata.ss_handler.get_preferred_media_types",
        return_value=media_types,
    ):
        rom = await handler.get_rom_by_id(ROM, 1207658934)

    metadata = rom.get("gog_metadata", {})
    assert metadata.get("logo_url") == "https://images.gog-statics.com/logo.png"
    logo_folder = fs_resource_handler.get_media_resources_path(
        3, 7, MetadataMediaType.LOGO
    )
    assert metadata.get("logo_path") == (
        f"{logo_folder}/logo.png" if records_path else None
    )


async def test_get_matched_rom_by_id_records_no_logo_path():
    handler, _ = _handler()

    with patch(
        "handler.metadata.ss_handler.get_preferred_media_types",
        return_value=[MetadataMediaType.LOGO],
    ):
        rom = await handler.get_matched_rom_by_id(1207658934, "win")

    assert "logo_path" not in rom.get("gog_metadata", {})


def _unavailable() -> HTTPException:
    return HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE)


async def test_get_rom_by_id_matches_without_gamesdb_during_an_outage():
    handler, service = _handler()
    service.get_gamesdb_release.side_effect = _unavailable()

    rom = await handler.get_rom_by_id(ROM, 1207658934)

    assert rom.get("gog_id") == 1207658934


async def test_get_rom_by_id_skips_a_dlc_gog_cannot_serve():
    handler = _dlc_handler(release=None)
    second_expansion = _dlc(12, "Dungeon Keeper 2 - Second Expansion", installable=True)
    games: dict[int, GogGame | HTTPException] = {
        11: _unavailable(),
        12: second_expansion,
        1207658934: DK2_WITH_DLCS,
    }

    async def get_game(product_id: int) -> GogGame | None:
        game = games.get(product_id)
        if isinstance(game, HTTPException):
            raise game
        return game

    cast(MagicMock, handler.gog_service).get_game = AsyncMock(side_effect=get_game)

    rom = await handler.get_rom_by_id(ROM, 1207658934)

    dlcs = rom.get("gog_metadata", {}).get("dlcs", [])
    assert [dlc["id"] for dlc in dlcs] == [12]


async def test_get_rom_by_id_raises_when_the_product_is_unavailable():
    handler, service = _handler()
    service.get_game.side_effect = _unavailable()

    with pytest.raises(HTTPException):
        await handler.get_rom_by_id(ROM, 1207658934)
