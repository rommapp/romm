import asyncio
import ftplib
import ipaddress
from typing import get_args

import pytest
from pydantic import ValidationError
from tests.handler.sync.push_pull.fakes import FakeRemote
from tests.handler.sync.retroarch.test_psp import _build_fake_sfo

from handler.sync.push_pull import consoles
from handler.sync.push_pull.consoles import (
    CONSOLE_PROFILES,
    PS3,
    PS4,
    ConsoleClient,
    ConsoleLocation,
    ConsoleProbe,
    ConsoleSyncConfig,
    ConsoleUser,
    console_sync_config,
    probe_console,
    title_id_of,
)
from handler.sync.push_pull.ftp import FtpRemote
from handler.sync.push_pull.locations import normalize_title_id
from handler.sync.push_pull.remote import RemoteEntry, RemoteUnreachable
from models.platform import Platform

PS3_SAVEDATA = PS3.savedata_path("00000001")
PS4_SAVEDATA = PS4.savedata_path("1cabafc9")


@pytest.fixture(autouse=True)
def console_hosts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        consoles, "CONSOLE_NETWORKS", (ipaddress.ip_network("192.168.1.0/24"),)
    )


def build_sfo(**fields: str) -> bytes:
    return _build_fake_sfo(dict(fields))


def _location(profile=PS3) -> ConsoleLocation:
    return ConsoleLocation(
        platform=Platform(slug=profile.client, fs_slug=profile.client),
        path=profile.savedata_path("00000001"),
        profile=profile,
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


def test_every_console_client_has_a_profile():
    assert set(CONSOLE_PROFILES) == set(get_args(ConsoleClient))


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

    def test_rejects_a_local_address_outside_sync_console_hosts(self):
        with pytest.raises(ValueError, match="SYNC_CONSOLE_HOSTS"):
            console_sync_config(PS3, "10.0.0.5", {"user_id": "00000001"})

    def test_an_empty_allowlist_admits_no_console(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setattr(consoles, "CONSOLE_NETWORKS", ())

        with pytest.raises(ValueError, match="SYNC_CONSOLE_HOSTS"):
            console_sync_config(PS3, "192.168.1.20", {"user_id": "00000001"})

    def test_skips_entries_that_are_not_networks(self):
        assert consoles._networks(["192.168.1.0/24", "console.local", "10.0.0.7"]) == (
            ipaddress.ip_network("192.168.1.0/24"),
            ipaddress.ip_network("10.0.0.7/32"),
        )

    def test_rejects_invalid_settings(self):
        with pytest.raises(ValueError, match="1cabafc9 is not a PlayStation 3 user"):
            console_sync_config(PS3, "192.168.1.20", {"user_id": "1cabafc9"})


class TestPS3Location:
    def test_a_save_has_a_param_sfo(self):
        assert _location().is_complete({"PARAM.SFO", "SAVEDATA.000"})
        assert not _location().is_complete({"SAVEDATA.000"})

    @pytest.mark.parametrize(
        ("name", "is_dir", "held"),
        [
            ("BLES01138SAVE", True, True),
            ("BLES01138SAVE", False, False),
            ("NP0APOLLO-OPTIONS", True, False),
            ("BLES01138SAVE.ROMMNEW", True, False),
        ],
    )
    def test_holds_only_save_folders(self, name: str, is_dir: bool, held: bool):
        assert _location().holds(RemoteEntry(name, is_dir, 0, None)) is held

    def test_keeps_saves_for_this_console_only(self):
        location = _location()

        assert (location.unit, location.portable, location.emulator) == (
            "folder",
            False,
            "ps3",
        )
        assert location.max_bytes == PS3.folder_max_bytes

    async def test_save_title_is_read_from_param_sfo(self):
        remote = FakeRemote()
        folder = f"{PS3_SAVEDATA}/BLES01138SAVE"
        remote.add_file(f"{folder}/PARAM.SFO", build_sfo(TITLE="Far Cry 3"))

        title = await _location().save_title(remote, folder, {"PARAM.SFO"})

        assert title == "Far Cry 3"

    async def test_no_save_title_without_param_sfo(self):
        folder = f"{PS3_SAVEDATA}/BLES01138SAVE"

        assert await _location().save_title(FakeRemote(), folder, {"DATA"}) is None


class TestPS4Location:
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
        assert _location(PS4).is_complete(names) is expected

    def test_paths(self):
        assert PS4.savedata_path("1cabafc9") == "/user/home/1cabafc9/savedata"
        assert PS4.save_folder_pattern.match("CUSA18886")
        assert not PS4.save_folder_pattern.match("sce_backup")

    async def test_save_title_comes_from_the_installed_game(self):
        remote = FakeRemote()
        remote.add_file(
            "/system_data/priv/appmeta/CUSA18886/param.sfo",
            build_sfo(TITLE="Sackboy™: A Big Adventure"),
        )

        title = await _location(PS4).save_title(
            remote, f"{PS4_SAVEDATA}/CUSA18886", set()
        )

        assert title == "Sackboy™: A Big Adventure"

    async def test_no_save_title_without_the_game_metadata(self):
        title = await _location(PS4).save_title(
            FakeRemote(), f"{PS4_SAVEDATA}/CUSA00001", set()
        )

        assert title is None


class TestUsers:
    async def test_lists_profiles_with_the_names_the_console_shows(self):
        remote = FakeRemote()
        remote.add_file("/dev_hdd0/home/00000002/localusername", b"Guest\x00\x00")
        remote.add_file("/dev_hdd0/home/00000001/localusername", "Fil2k™".encode())
        remote.add_dir("/dev_hdd0/home/00000003")
        remote.add_dir("/dev_hdd0/home/not-a-user")

        users = await PS3.users(remote)

        assert users == [
            ConsoleUser("00000001", "Fil2k™"),
            ConsoleUser("00000002", "Guest"),
            ConsoleUser("00000003", None),
        ]

    async def test_reads_a_ps4_profile_name(self):
        remote = FakeRemote()
        remote.add_dir(PS4_SAVEDATA)
        remote.add_file("/user/home/1cabafc9/username.dat", b"Fil2k")

        assert await PS4.users(remote) == [ConsoleUser("1cabafc9", "Fil2k")]

    async def test_no_profiles_without_a_home_folder(self):
        assert await PS4.users(FakeRemote()) == []

    async def test_reads_at_most_the_profile_cap(self):
        remote = FakeRemote()
        for i in range(consoles._MAX_USERS + 5):
            remote.add_file(f"/dev_hdd0/home/{i:08d}/localusername", b"P")

        users = await PS3.users(remote)

        assert len(users) == consoles._MAX_USERS
        assert users[0].id == "00000000"


class TestProbeConsole:
    @pytest.fixture
    def remote(self, monkeypatch: pytest.MonkeyPatch) -> FakeRemote:
        remote = FakeRemote()
        remote.add_file("/dev_hdd0/home/00000001/localusername", b"Fil2k")

        async def reachable(host: str, port: int) -> bool:
            return True

        async def connect(
            host: str, port: int, socket_timeout: float, deadline: float
        ) -> FakeRemote:
            return remote

        monkeypatch.setattr(consoles, "is_reachable", reachable)
        monkeypatch.setattr(FtpRemote, "connect", connect)
        return remote

    async def test_lists_the_users_of_a_console_that_answers(self, remote: FakeRemote):
        result = await probe_console(PS3, "192.168.1.115", 21)

        assert result == ConsoleProbe(
            reachable=True, is_ftp=True, users=[ConsoleUser("00000001", "Fil2k")]
        )
        assert remote.closed

    async def test_nothing_answering_is_unreachable(
        self, remote: FakeRemote, monkeypatch: pytest.MonkeyPatch
    ):
        async def unreachable(host: str, port: int) -> bool:
            return False

        monkeypatch.setattr(consoles, "is_reachable", unreachable)

        result = await probe_console(PS3, "192.168.1.115", 21)

        assert result == ConsoleProbe(reachable=False, is_ftp=False, users=[])

    async def test_a_server_that_is_not_ftp_is_reachable_only(
        self, remote: FakeRemote, monkeypatch: pytest.MonkeyPatch
    ):
        async def refuse(
            host: str, port: int, socket_timeout: float, deadline: float
        ) -> FakeRemote:
            raise RemoteUnreachable(f"{host} port {port}: EOFError")

        monkeypatch.setattr(FtpRemote, "connect", refuse)

        result = await probe_console(PS3, "192.168.1.115", 80)

        assert result == ConsoleProbe(reachable=True, is_ftp=False, users=[])

    async def test_a_listing_error_still_reports_ftp(
        self, remote: FakeRemote, monkeypatch: pytest.MonkeyPatch
    ):
        async def fail(path: str) -> list[RemoteEntry]:
            raise ftplib.error_temp("421 too many connections")

        monkeypatch.setattr(remote, "list", fail)

        result = await probe_console(PS3, "192.168.1.115", 21)

        assert result == ConsoleProbe(reachable=True, is_ftp=True, users=[])
        assert remote.closed

    async def test_a_listing_past_the_deadline_still_reports_ftp(
        self, remote: FakeRemote, monkeypatch: pytest.MonkeyPatch
    ):
        async def stall(path: str) -> list[RemoteEntry]:
            await asyncio.sleep(60)
            return []

        monkeypatch.setattr(consoles, "PROBE_DEADLINE_SECONDS", 0.05)
        monkeypatch.setattr(remote, "list", stall)

        result = await probe_console(PS3, "192.168.1.115", 21)

        assert result == ConsoleProbe(reachable=True, is_ftp=True, users=[])
        assert remote.closed
