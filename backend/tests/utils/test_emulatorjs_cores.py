from utils import emulatorjs_cores
from utils.emulatorjs_cores import EJS_CORES_BY_PLATFORM
from utils.platform_slugs import UniversalPlatformSlug as UPS


def test_each_arcade_family_gets_the_cores_that_run_its_sets():
    assert EJS_CORES_BY_PLATFORM[UPS.MAME] == ["mame2003_plus", "mame2003"]
    assert EJS_CORES_BY_PLATFORM[UPS.FBNEO] == ["fbneo"]
    assert EJS_CORES_BY_PLATFORM[UPS.FBA] == [
        "fbneo",
        "fbalpha2012_cps1",
        "fbalpha2012_cps2",
    ]
    assert "fbneo" in EJS_CORES_BY_PLATFORM[UPS.ARCADE]


def test_a_board_emulatorjs_cannot_run_has_no_core():
    assert UPS.NAOMI not in EJS_CORES_BY_PLATFORM
    assert UPS.MAME_ADVMAME not in EJS_CORES_BY_PLATFORM


def test_a_netplay_core_missing_from_the_install_is_not_offered(tmp_path, monkeypatch):
    monkeypatch.setattr(emulatorjs_cores, "NETCORE_PATHS", (tmp_path,))
    cores = {"nes": ["built", "missing"], "gb": ["missing"]}

    assert emulatorjs_cores.installed_netcores(cores) == {}

    (tmp_path / "built.json").write_text("{}")
    assert emulatorjs_cores.installed_netcores(cores) == {"nes": ["built"]}


def test_netplay_cores_are_offered_only_where_the_player_exists():
    netplay_platforms = {
        *emulatorjs_cores.ROLLBACK_CORES_BY_PLATFORM,
        *emulatorjs_cores.LINK_CORES_BY_PLATFORM,
    }

    assert netplay_platforms <= EJS_CORES_BY_PLATFORM.keys()


def test_a_rollback_core_is_one_the_platform_plays_alone_too():
    for slug, cores in emulatorjs_cores.ROLLBACK_CORES_BY_PLATFORM.items():
        assert set(cores) <= set(EJS_CORES_BY_PLATFORM[slug])


def test_the_nintendo_64_plays_online_through_its_rollback_core():
    cores = emulatorjs_cores.ROLLBACK_CORES_BY_PLATFORM
    assert cores[UPS.N64] == ["mupen64plus_next"]


def test_every_platform_of_a_netplay_core_is_offered_or_left_out_on_purpose():
    rollback = emulatorjs_cores.ROLLBACK_CORES_BY_PLATFORM
    netplay_cores = {core for cores in rollback.values() for core in cores}
    missing = {
        platform
        for platform, cores in EJS_CORES_BY_PLATFORM.items()
        if platform not in rollback and netplay_cores & set(cores)
    }

    needs_bios = {UPS.FDS, UPS.SEGACD, UPS.TURBOGRAFX_CD}
    one_pad = {UPS.GAMEGEAR}
    untested = {UPS.SUPERGRAFX}
    assert missing == needs_bios | one_pad | untested
