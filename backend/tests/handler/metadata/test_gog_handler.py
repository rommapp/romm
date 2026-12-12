import json
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException, status
from tests.installer_files import (
    distribution_xml,
    inno_setup_installer,
    makeself_installer,
    makeself_script,
    xar_package,
)
from tests.pe_files import pe_file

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
    GOG_INSTALLER_COMPANY,
    GOG_LINUX_LABEL_SUFFIX,
    GOG_MACOS_PACKAGE_ID,
    GOG_SEARCH_RESULT_LIMIT,
    GOG_VERTICAL_COVER_SIZE,
    GogHandler,
    _slug_starts_installer,
    extract_gog_metadata,
)
from models.rom import Rom, RomFile

ROM_DIR = "roms/win/Dungeon Keeper 2 (1999)"
ROM = MagicMock(spec=Rom, id=7, platform_id=3)
INSTALLER = "setup_dungeon_keepertm_2_1.7_alttab_hotfix_(77775).exe"
GOG_INSTALLER_STRINGS = {
    "CompanyName": GOG_INSTALLER_COMPANY,
    "ProductName": "Dungeon Keeper™ 2",
}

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


def _write_installer(
    library: Path,
    strings: dict[str, str],
    file_name: str = INSTALLER,
    file_path: str = ROM_DIR,
) -> RomFile:
    folder = library / file_path
    folder.mkdir(parents=True, exist_ok=True)
    (folder / file_name).write_bytes(pe_file(strings))
    return _rom_file(file_name, file_path)


def _write_file(library: Path, file_name: str, data: bytes) -> RomFile:
    folder = library / ROM_DIR
    folder.mkdir(parents=True, exist_ok=True)
    (folder / file_name).write_bytes(data)
    return _rom_file(file_name)


def _write_pkg(
    library: Path, file_name: str, title: str, package_id: str = GOG_MACOS_PACKAGE_ID
) -> RomFile:
    return _write_file(
        library, file_name, xar_package(distribution_xml(title, package_id))
    )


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
    installer = _write_installer(library, GOG_INSTALLER_STRINGS)

    with patch("handler.metadata.gog_handler.GOG_API_ENABLED", False):
        rom = await handler.get_rom(ROM, "Dungeon Keeper 2 (1999)", [installer])

    assert rom == {"gog_id": None}
    service.search_products.assert_not_awaited()


async def test_get_rom_builds_the_rom_from_the_product(library: Path):
    handler, service = _handler([DK2_PRODUCT])
    installer = _write_installer(library, GOG_INSTALLER_STRINGS)

    rom = await handler.get_rom(ROM, "Dungeon Keeper 2 (1999)", [installer])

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


async def test_get_rom_skips_installers_from_other_publishers(library: Path):
    handler, service = _handler([DK2_PRODUCT])
    installer = _write_installer(
        library, {"CompanyName": "www.LavaLit.com", "ProductName": "OpenBOR"}
    )

    rom = await handler.get_rom(ROM, "Dungeon Keeper 2 (1999)", [installer])

    assert rom == {"gog_id": None}
    service.search_products.assert_not_awaited()


async def test_get_rom_skips_folders_without_an_installer(library: Path):
    handler, service = _handler([DK2_PRODUCT])

    rom = await handler.get_rom(
        ROM, "Rayman Redemption (2020).zip", [_rom_file("Rayman Redemption (2020).zip")]
    )

    assert rom == {"gog_id": None}
    service.search_products.assert_not_awaited()


async def test_get_rom_reads_the_base_game_installer_over_dlc(library: Path):
    handler, service = _handler([DK2_PRODUCT])
    dlc = _write_installer(
        library,
        {"CompanyName": "GOG.com", "ProductName": "Dungeon Keeper 2 - Soundtrack"},
        file_name="setup_dungeon_keeper_2_soundtrack_1.0_(1).exe",
        file_path=f"{ROM_DIR}/dlc/Soundtrack",
    )
    installer = _write_installer(library, GOG_INSTALLER_STRINGS)

    await handler.get_rom(ROM, "Dungeon Keeper 2 (1999)", [dlc, installer])

    service.search_products.assert_awaited_once_with("Dungeon Keeper 2")


async def test_get_rom_reads_a_gog_installer_below_another_publishers(library: Path):
    handler, service = _handler([DK2_PRODUCT])
    script = _write_file(library, "install.sh", b"#!/bin/sh\necho installing\n")
    installer = _write_installer(
        library, GOG_INSTALLER_STRINGS, file_path=f"{ROM_DIR}/installers"
    )

    rom = await handler.get_rom(ROM, "Dungeon Keeper 2 (1999)", [script, installer])

    service.search_products.assert_awaited_once_with("Dungeon Keeper 2")
    assert rom["gog_id"] == 1207658934


async def test_get_rom_reads_one_of_two_installers_sharing_a_name(library: Path):
    handler, service = _handler([DK2_PRODUCT])
    english = _write_installer(
        library, GOG_INSTALLER_STRINGS, file_path=f"{ROM_DIR}/en"
    )
    german = _write_installer(library, GOG_INSTALLER_STRINGS, file_path=f"{ROM_DIR}/de")

    rom = await handler.get_rom(ROM, "Dungeon Keeper 2 (1999)", [english, german])

    assert rom["gog_id"] == 1207658934


async def test_get_rom_matches_the_slug_the_installer_is_named_after(library: Path):
    renamed = _product("1207658934", "Dungeon Keeper Gold", "dungeon_keeper_2")
    handler, service = _handler([renamed])
    installer = _write_installer(
        library,
        GOG_INSTALLER_STRINGS,
        file_name="setup_dungeon_keeper_2_1.7_(77775).exe",
    )

    rom = await handler.get_rom(ROM, "Dungeon Keeper 2 (1999)", [installer])

    assert rom["gog_id"] == 1207658934


async def test_get_rom_matches_another_edition_of_the_title(library: Path):
    goty = _product("1454315831", "Fallout 3: Game of the Year Edition", "fallout_3")
    handler, service = _handler([goty])
    installer = _write_installer(
        library,
        {"CompanyName": "GOG.com", "ProductName": "Fallout 3"},
        file_name="setup_fallout3_1.7.0.3_(12034).exe",
    )

    await handler.get_rom(ROM, "Fallout 3 (2008)", [installer])

    service.get_game.assert_awaited_once_with(1454315831)


async def test_get_rom_matches_a_title_without_its_apostrophe(library: Path):
    dogma = _product("1207659065", "Dragon's Dogma: Dark Arisen", "dragons_dogma")
    handler, service = _handler([dogma])
    installer = _write_installer(
        library,
        {"CompanyName": "GOG.com", "ProductName": "Dragons Dogma - Dark Arisen"},
        file_name="setup_ddda_1.0.0.18_(12573).exe",
    )

    await handler.get_rom(ROM, "Dragons Dogma - Dark Arisen (2013)", [installer])

    service.get_game.assert_awaited_once_with(1207659065)


async def test_get_rom_rejects_a_sequel(library: Path):
    sequel = _product("1940915063", "Darkest Dungeon® II", "darkest_dungeon_ii")
    handler, service = _handler([sequel])
    installer = _write_installer(
        library,
        {"CompanyName": "GOG.com", "ProductName": "Darkest Dungeon®"},
        file_name="setup_darkest_dungeon_26186a_(58812).exe",
    )

    rom = await handler.get_rom(ROM, "Darkest Dungeon (2016)", [installer])

    assert rom == {"gog_id": None}
    service.get_game.assert_not_awaited()


async def test_get_rom_falls_back_to_the_folder_name(library: Path):
    handler, service = _handler()
    service.search_products.side_effect = [
        [],
        [_product("1207658934", "Dungeon Keeper 2", "dungeon_keeper_2")],
    ]
    installer = _write_installer(
        library, {"CompanyName": "GOG.com", "ProductName": "DK2 Setup"}
    )

    rom = await handler.get_rom(ROM, "Dungeon Keeper 2 (1999)", [installer])

    assert [call.args[0] for call in service.search_products.await_args_list] == [
        "DK2 Setup",
        "Dungeon Keeper 2",
    ]
    assert rom["gog_id"] == 1207658934


@pytest.mark.parametrize(
    "listed",
    [
        "{app}\\goggame-1207658934.info",
        "{app}\\goggame-1207658934.dll",
        "SOFTWARE\\GOG.COM\\1207658934",
    ],
    ids=["info file", "older build without one", "registry key of an older one"],
)
async def test_get_rom_reads_the_product_id_a_windows_installer_lists(
    library: Path, listed: str
):
    handler, service = _handler([DK2_PRODUCT])
    installer = _write_file(
        library, INSTALLER, inno_setup_installer(GOG_INSTALLER_STRINGS, [listed])
    )

    rom = await handler.get_rom(ROM, "DK2", [installer])

    service.search_products.assert_not_awaited()
    service.get_game.assert_awaited_once_with(1207658934)
    assert rom["gog_id"] == 1207658934


async def test_get_rom_reads_the_product_id_a_linux_installer_lists(library: Path):
    handler, service = _handler([DK2_PRODUCT])
    installer = _write_file(
        library,
        "dungeon_keeper_2_1_7_77777.sh",
        makeself_installer(
            f"Dungeon Keeper™ 2{GOG_LINUX_LABEL_SUFFIX}",
            ["data/noarch/game/goggame-1207658934.info", "data/noarch/start.sh"],
        ),
    )

    rom = await handler.get_rom(ROM, "DK2", [installer])

    service.search_products.assert_not_awaited()
    assert rom["gog_id"] == 1207658934


@pytest.mark.parametrize(
    "file_name, contents",
    [
        (
            INSTALLER,
            inno_setup_installer(
                GOG_INSTALLER_STRINGS, [f"{{app}}\\goggame-{'1' * 5000}.info"]
            ),
        ),
        (
            "dungeon_keeper_2_1_7_77777.sh",
            makeself_installer(
                f"Dungeon Keeper™ 2{GOG_LINUX_LABEL_SUFFIX}",
                [f"data/noarch/game/goggame-{'1' * 5000}.info"],
            ),
        ),
    ],
    ids=["windows", "linux"],
)
async def test_get_rom_ignores_an_overlong_listed_product_id(
    library: Path, file_name: str, contents: bytes
):
    handler, service = _handler([DK2_PRODUCT])
    installer = _write_file(library, file_name, contents)

    rom = await handler.get_rom(ROM, "DK2", [installer])

    service.search_products.assert_awaited_once_with("Dungeon Keeper 2")
    assert rom["gog_id"] == 1207658934


async def test_get_rom_searches_the_title_when_gog_has_no_product_for_the_id(
    library: Path,
):
    handler, service = _handler([DK2_PRODUCT])
    service.get_game.side_effect = [None, DUNGEON_KEEPER_2]
    installer = _write_file(
        library,
        INSTALLER,
        inno_setup_installer(GOG_INSTALLER_STRINGS, ["{app}\\goggame-1.info"]),
    )

    rom = await handler.get_rom(ROM, "DK2", [installer])

    assert service.get_game.await_args_list[0].args == (1,)
    service.search_products.assert_awaited_once_with("Dungeon Keeper 2")
    assert rom["gog_id"] == 1207658934


async def test_get_rom_prefers_the_game_to_a_dlc_beside_it_by_id(library: Path):
    handler, service = _handler()
    dlc_game: GogGame = {
        **DUNGEON_KEEPER_2,
        "_embedded": {**DUNGEON_KEEPER_2["_embedded"], "productType": "DLC"},
    }
    service.get_game.side_effect = lambda gog_id: (
        dlc_game if gog_id == 1 else DUNGEON_KEEPER_2
    )
    dlc = _write_file(
        library,
        "setup_dungeon_keeper_2_bonus_pack_1.0.exe",
        inno_setup_installer(GOG_INSTALLER_STRINGS, ["{app}\\goggame-1.info"]),
    )
    game = _write_file(
        library,
        INSTALLER,
        inno_setup_installer(GOG_INSTALLER_STRINGS, ["{app}\\goggame-1207658934.info"]),
    )

    rom = await handler.get_rom(ROM, "DK2", [dlc, game])

    service.search_products.assert_not_awaited()
    # The game picked over the DLC is built from that fetch, not fetched again.
    assert [call.args for call in service.get_game.await_args_list] == [
        (1,),
        (1207658934,),
    ]
    assert rom["gog_id"] == 1207658934


async def test_get_rom_searches_the_title_when_only_a_dlc_lists_its_id(
    library: Path,
):
    handler, service = _handler([DK2_PRODUCT])
    dlc_game: GogGame = {
        **DUNGEON_KEEPER_2,
        "_embedded": {**DUNGEON_KEEPER_2["_embedded"], "productType": "DLC"},
    }
    service.get_game.side_effect = lambda gog_id: (
        dlc_game if gog_id == 1 else DUNGEON_KEEPER_2
    )
    dlc = _write_file(
        library,
        "setup_dungeon_keeper_2_bonus_pack_1.0.exe",
        inno_setup_installer(GOG_INSTALLER_STRINGS, ["{app}\\goggame-1.info"]),
    )
    game = _write_file(
        library, INSTALLER, inno_setup_installer(GOG_INSTALLER_STRINGS, [])
    )

    rom = await handler.get_rom(ROM, "DK2", [dlc, game])

    service.search_products.assert_awaited()
    assert rom["gog_id"] == 1207658934


async def test_get_rom_searches_a_linux_installer_by_folder_name(library: Path):
    handler, service = _handler([DK2_PRODUCT])
    installer = _rom_file("gog_dungeon_keeper_2_2.0.0.1.sh")

    rom = await handler.get_rom(ROM, "Dungeon Keeper 2 (1999)", [installer])

    service.search_products.assert_awaited_once_with("Dungeon Keeper 2")
    assert rom["gog_id"] == 1207658934


async def test_get_rom_reads_the_title_of_a_linux_installer(library: Path):
    handler, service = _handler([DK2_PRODUCT])
    installer = _write_file(
        library,
        "dungeon_keeper_2_1_7_77777.sh",
        makeself_script(f"Dungeon Keeper™ 2{GOG_LINUX_LABEL_SUFFIX}"),
    )

    rom = await handler.get_rom(ROM, "DK2", [installer])

    assert service.search_products.await_args_list[0].args[0] == "Dungeon Keeper 2"
    assert rom["gog_id"] == 1207658934


async def test_get_rom_searches_an_installer_title_without_its_language(
    library: Path,
):
    handler, service = _handler()
    service.search_products.side_effect = [[], [DK2_PRODUCT]]
    installer = _write_file(
        library,
        "dungeon_keeper_2_german_1_7_77777.sh",
        makeself_script(f"Dungeon Keeper 2 (German){GOG_LINUX_LABEL_SUFFIX}"),
    )

    rom = await handler.get_rom(ROM, "DK2", [installer])

    searched = [call.args[0] for call in service.search_products.await_args_list]
    assert searched == ["Dungeon Keeper 2 (German)", "Dungeon Keeper 2"]
    assert rom["gog_id"] == 1207658934


async def test_get_rom_skips_shell_scripts_gog_did_not_build(library: Path):
    handler, service = _handler([DK2_PRODUCT])
    script = _write_file(
        library, "dungeon_keeper_2_1_7.sh", makeself_script("Dungeon Keeper 2")
    )

    rom = await handler.get_rom(ROM, "Dungeon Keeper 2 (1999)", [script])

    assert rom == {"gog_id": None}
    service.search_products.assert_not_awaited()


async def test_get_rom_reads_the_title_of_a_macos_installer(library: Path):
    handler, service = _handler([DK2_PRODUCT])
    installer = _write_pkg(
        library, "dungeon_keeper_2_enUS_1_7_.pkg", "Dungeon Keeper™ 2"
    )

    rom = await handler.get_rom(ROM, "DK2", [installer])

    assert service.search_products.await_args_list[0].args[0] == "Dungeon Keeper 2"
    assert rom["gog_id"] == 1207658934


async def test_get_rom_skips_packages_gog_did_not_build(library: Path):
    handler, service = _handler([DK2_PRODUCT])
    package = _write_pkg(
        library,
        "dungeon_keeper_2.pkg",
        "Dungeon Keeper 2",
        package_id="com.example.installer",
    )

    rom = await handler.get_rom(ROM, "Dungeon Keeper 2 (1999)", [package])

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
    handler, service = _handler([DK2_PRODUCT])
    patch_file = _write_pkg(
        library,
        "dungeon_keeper_2_czech_language_patch_1_7.pkg",
        "Dungeon Keeper 2 - Czech Language Patch",
    )
    game = _write_pkg(library, "dungeon_keeper_2_english_1_7.pkg", "Dungeon Keeper 2")

    await handler.get_rom(ROM, "DK2", [patch_file, game])

    searched = [call.args[0] for call in service.search_products.await_args_list]
    assert searched == ["Dungeon Keeper 2"]


async def test_get_rom_searches_a_macos_game_before_its_dlc(library: Path):
    handler, service = _handler([DK2_PRODUCT])
    dlc = _write_pkg(
        library, "dlc_dungeon_keeper_2_bonus_pack_enUS_1_7_.pkg", "DK2 Bonus Pack"
    )
    game = _write_pkg(library, "dungeon_keeper_2_enUS_1_7_.pkg", "Dungeon Keeper 2")

    await handler.get_rom(ROM, "DK2", [dlc, game])

    assert service.search_products.await_args_list[0].args[0] == "Dungeon Keeper 2"


async def test_get_rom_tries_the_next_installer_when_the_first_is_dlc(library: Path):
    handler, service = _handler()
    witcher = _product(
        "1495134320",
        "The Witcher 3: Wild Hunt - Game of the Year Edition",
        "the_witcher_3_wild_hunt_game_of_the_year_edition",
    )
    service.search_products.side_effect = [[], [witcher]]
    dlc = _write_installer(
        library,
        {"CompanyName": "GOG.com", "ProductName": "Blood and Wine"},
        file_name="setup_the_witcher_3_wild_hunt_-_blood_and_wine_1.0.exe",
    )
    game = _write_installer(
        library,
        {
            "CompanyName": "GOG.com",
            "ProductName": "The Witcher 3: Wild Hunt - Game of the Year Edition",
        },
        file_name="setup_the_witcher_3_wild_hunt_-_game_of_the_year_edition_4.04.exe",
    )

    await handler.get_rom(ROM, "The Witcher 3", [game, dlc])

    service.get_game.assert_awaited_once_with(1495134320)


async def test_get_rom_searches_each_title_once(library: Path):
    handler, service = _handler()
    installer = _write_installer(
        library, {"CompanyName": "GOG.com", "ProductName": "DK2 Setup"}
    )

    rom = await handler.get_rom(
        ROM, "Dungeon Keeper ~ Dungeon Keeper 2 (1999)", [installer]
    )

    assert [call.args[0] for call in service.search_products.await_args_list] == [
        "DK2 Setup",
        "Dungeon Keeper ~ Dungeon Keeper 2",
        "Dungeon Keeper",
        "Dungeon Keeper 2",
    ]
    assert rom == {"gog_id": None}


async def test_get_rom_raises_when_gog_is_down(library: Path):
    handler, service = _handler()
    service.search_products.side_effect = HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE
    )
    installer = _write_installer(library, GOG_INSTALLER_STRINGS)

    with pytest.raises(HTTPException):
        await handler.get_rom(ROM, "Dungeon Keeper 2 (1999)", [installer])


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
