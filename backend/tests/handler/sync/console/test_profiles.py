import pytest
from pydantic import ValidationError
from tests.handler.sync.console.fakes import PS4_SAVEDATA, FakeConsole, build_sfo

from handler.sync.console.profiles import (
    PS3,
    PS4,
    ConsoleSyncConfig,
    console_sync_config,
    normalize_title_id,
    title_id_of,
)


class TestTitleIds:
    @pytest.mark.parametrize(
        ("name", "expected"),
        [
            ("BLES01138SAVAUTOSAVE_SLOT1_SAV", "BLES01138"),
            ("BCES00006", "BCES00006"),
            ("CUSA18886", "CUSA18886"),
            ("NP0APOLLO-OPTIONS", None),
            ("bles01138", None),
        ],
    )
    def test_title_id_of(self, name: str, expected: str | None):
        assert title_id_of(name) == expected

    def test_normalize_drops_the_dash(self):
        assert normalize_title_id("bles-01138") == "BLES01138"


class TestConsoleSyncConfig:
    def test_defaults_to_the_console_port(self):
        assert ConsoleSyncConfig.of(PS3, {"user_id": "00000001"}).ftp_port == 21
        assert ConsoleSyncConfig.of(PS4, {"user_id": "1cabafc9"}).ftp_port == 2121

    @pytest.mark.parametrize(
        ("profile", "sync_config"),
        [
            (PS3, {}),
            (PS3, {"user_id": "1"}),
            (PS3, {"user_id": "1cabafc9"}),
            (PS4, {"user_id": "00000001X"}),
            (PS3, {"user_id": "00000001", "ftp_port": 0}),
        ],
    )
    def test_rejects_invalid_settings(self, profile, sync_config: dict[str, object]):
        with pytest.raises(ValidationError):
            ConsoleSyncConfig.of(profile, sync_config)


class TestConsoleSyncConfigOfDevice:
    def test_stores_the_checked_settings_without_extra_keys(self):
        stored = console_sync_config(
            PS3, "192.168.1.20", {"user_id": "00000001", "ssh_host": "x"}
        )
        assert stored == {"ftp_port": 21, "user_id": "00000001"}

    @pytest.mark.parametrize(
        "address", [None, "127.0.0.1", "8.8.8.8", "0.0.0.0", "console.local"]
    )
    def test_rejects_an_address_off_the_local_network(self, address: str | None):
        with pytest.raises(ValueError, match="local network"):
            console_sync_config(PS3, address, {"user_id": "00000001"})

    def test_rejects_invalid_settings(self):
        with pytest.raises(ValueError, match="1cabafc9 is not a PlayStation 3 user"):
            console_sync_config(PS3, "192.168.1.20", {"user_id": "1cabafc9"})


class TestPS3Profile:
    def test_a_save_has_a_param_sfo(self):
        assert PS3.is_save({"PARAM.SFO", "SAVEDATA.000"})
        assert not PS3.is_save({"SAVEDATA.000"})

    async def test_save_title_is_read_from_param_sfo(self):
        console = FakeConsole()
        folder = f"{console.savedata}/BLES01138SAVE"
        console.add_file(f"{folder}/PARAM.SFO", build_sfo(TITLE="Far Cry 3"))

        assert await PS3.save_title(console, folder, {"PARAM.SFO"}) == "Far Cry 3"

    async def test_no_save_title_without_param_sfo(self):
        console = FakeConsole()
        folder = f"{console.savedata}/BLES01138SAVE"

        assert await PS3.save_title(console, folder, {"SAVEDATA.000"}) is None


class TestPS4Profile:
    @pytest.mark.parametrize(
        ("names", "expected"),
        [
            ({"sdimg_SAVEDATA00", "SAVEDATA00.bin"}, True),
            (
                {
                    "sdimg_PROFILE",
                    "PROFILE.bin",
                    "sdimg_sce_bu_PROFILE",
                    "sce_bu_PROFILE.bin",
                },
                True,
            ),
            ({"sdimg_SAVEDATA00"}, False),
            ({"SAVEDATA00.bin"}, False),
            ({"sdimg_A", "A.bin", "notes.txt"}, False),
            (set(), False),
        ],
    )
    def test_a_save_is_each_image_with_its_key(self, names: set[str], expected: bool):
        assert PS4.is_save(names) is expected

    def test_paths(self):
        assert PS4.savedata_path("1cabafc9") == "/user/home/1cabafc9/savedata"
        assert PS4.save_folder_pattern.match("CUSA18886")
        assert not PS4.save_folder_pattern.match("sce_backup")

    async def test_save_title_comes_from_the_installed_game(self):
        console = FakeConsole(PS4_SAVEDATA)
        console.add_file(
            "/system_data/priv/appmeta/CUSA18886/param.sfo",
            build_sfo(TITLE="Sackboy™: A Big Adventure"),
        )
        folder = f"{PS4_SAVEDATA}/CUSA18886"

        title = await PS4.save_title(console, folder, set())

        assert title == "Sackboy™: A Big Adventure"

    async def test_no_save_title_without_the_game_metadata(self):
        console = FakeConsole(PS4_SAVEDATA)

        assert await PS4.save_title(console, f"{PS4_SAVEDATA}/CUSA00001", set()) is None
