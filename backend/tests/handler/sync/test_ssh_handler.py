from collections.abc import Mapping
from pathlib import Path
from typing import Any
from unittest.mock import ANY, AsyncMock, MagicMock

import asyncssh
import pytest

from handler.sync import ssh_handler
from handler.sync.push_pull.remote import RemoteUnreachable
from handler.sync.ssh_handler import (
    CONNECT_TIMEOUT_SECONDS,
    SSHSyncHandler,
    get_ssh_sync_handler,
)


@pytest.fixture
def keys_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "keys"
    monkeypatch.setattr(ssh_handler, "SYNC_SSH_KEYS_PATH", str(path))
    return path


HOST_KEY = (
    "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOoOcFphVSisS5UKyUEUiJctlahXQzEK9QHClKgIPr0d"
)


@pytest.fixture
def known_hosts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "known_hosts"
    path.write_text(
        f"deck.local {HOST_KEY}\n[deck.local]:2222 {HOST_KEY}\n"
        f"192.168.1.20 {HOST_KEY}\n[odin.local]:2222 {HOST_KEY}\n"
    )
    monkeypatch.setattr(ssh_handler, "SYNC_SSH_KNOWN_HOSTS_PATH", str(path))
    return path


@pytest.fixture
def handler(keys_dir: Path) -> SSHSyncHandler:
    return SSHSyncHandler()


@pytest.fixture
def ssh_connect(mocker):
    return mocker.patch.object(asyncssh, "connect", AsyncMock(return_value=MagicMock()))


def _connect_kwargs(ssh_connect: AsyncMock) -> Mapping[str, Any]:
    call = ssh_connect.await_args
    assert call is not None
    return call.kwargs


class TestInit:
    def test_creates_the_keys_directory(self, keys_dir: Path):
        SSHSyncHandler()

        assert keys_dir.is_dir()

    def test_an_unwritable_keys_directory_is_a_clear_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        blocker = tmp_path / "not_a_dir"
        blocker.write_text("")
        monkeypatch.setattr(ssh_handler, "SYNC_SSH_KEYS_PATH", str(blocker / "keys"))

        with pytest.raises(RuntimeError, match="not writable"):
            SSHSyncHandler()


class TestConnect:
    async def test_uses_the_key_named_after_the_device(
        self, handler: SSHSyncHandler, keys_dir: Path, known_hosts: Path, ssh_connect
    ):
        (keys_dir / "deck-1.pem").write_text("key")

        await handler.connect(
            {"ssh_host": "deck.local", "ssh_password": "unused"}, device_id="deck-1"
        )

        ssh_connect.assert_awaited_once_with(
            host="deck.local",
            port=22,
            username="root",
            known_hosts=ANY,
            connect_timeout=CONNECT_TIMEOUT_SECONDS,
            config=None,
            client_keys=[str(keys_dir / "deck-1.pem")],
            agent_path=None,
            host_based_auth=False,
            gss_kex=False,
            gss_auth=False,
        )
        # The allowlist check and the connection share one parse of the file.
        call = ssh_connect.await_args
        assert call is not None
        assert isinstance(call.kwargs["known_hosts"], asyncssh.SSHKnownHosts)

    async def test_a_key_path_in_the_config_is_ignored(
        self, handler: SSHSyncHandler, keys_dir: Path, known_hosts: Path, ssh_connect
    ):
        (keys_dir / "deck-1.pem").write_text("key")
        (keys_dir / "someone-elses-deck.pem").write_text("key")

        await handler.connect(
            {
                "ssh_host": "deck.local",
                "ssh_port": 2222,
                "ssh_username": "deck",
                "ssh_key_path": str(keys_dir / "someone-elses-deck.pem"),
            },
            device_id="deck-1",
        )

        kwargs = _connect_kwargs(ssh_connect)
        assert (kwargs["port"], kwargs["username"]) == (2222, "deck")
        assert kwargs["client_keys"] == [str(keys_dir / "deck-1.pem")]

    async def test_a_key_path_in_the_config_is_not_a_way_in(
        self, handler: SSHSyncHandler, keys_dir: Path, known_hosts: Path, ssh_connect
    ):
        (keys_dir / "someone-elses-deck.pem").write_text("key")

        with pytest.raises(ValueError, match="No SSH authentication method"):
            await handler.connect(
                {
                    "ssh_host": "deck.local",
                    "ssh_key_path": str(keys_dir / "someone-elses-deck.pem"),
                },
                device_id="deck-1",
            )

        ssh_connect.assert_not_awaited()

    @pytest.mark.parametrize("device_id", ["", "../keys/deck-1", "sub/deck-1"])
    async def test_a_device_id_that_is_not_a_plain_name_has_no_key(
        self,
        handler: SSHSyncHandler,
        keys_dir: Path,
        known_hosts: Path,
        ssh_connect,
        device_id: str,
    ):
        (keys_dir / "deck-1.pem").write_text("key")
        (keys_dir / "sub").mkdir()
        (keys_dir / "sub" / "deck-1.pem").write_text("key")
        (keys_dir / ".pem").write_text("key")

        with pytest.raises(ValueError, match="No SSH authentication method"):
            await handler.connect({"ssh_host": "deck.local"}, device_id=device_id)

    async def test_falls_back_to_a_password_without_a_key(
        self, handler: SSHSyncHandler, known_hosts: Path, ssh_connect
    ):
        await handler.connect(
            {"ssh_host": "deck.local", "ssh_password": "hunter2"}, device_id="deck-1"
        )

        kwargs = _connect_kwargs(ssh_connect)
        assert kwargs["password"] == "hunter2"
        assert kwargs["client_keys"] is None

    async def test_refuses_without_any_credentials(
        self, handler: SSHSyncHandler, known_hosts: Path, ssh_connect
    ):
        with pytest.raises(ValueError, match="No SSH authentication method"):
            await handler.connect({"ssh_host": "deck.local"}, device_id="deck-1")

        ssh_connect.assert_not_awaited()

    async def test_refuses_without_a_known_hosts_file(
        self,
        handler: SSHSyncHandler,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        ssh_connect,
    ):
        monkeypatch.setattr(
            ssh_handler, "SYNC_SSH_KNOWN_HOSTS_PATH", str(tmp_path / "missing")
        )

        with pytest.raises(FileNotFoundError, match="known_hosts"):
            await handler.connect(
                {"ssh_host": "deck.local", "ssh_password": "hunter2"},
                device_id="deck-1",
            )

        ssh_connect.assert_not_awaited()

    @pytest.mark.parametrize(
        "host, port",
        [("192.168.1.20", 22), ("odin.local", 2222)],
    )
    async def test_connects_to_a_host_in_known_hosts(
        self, handler: SSHSyncHandler, known_hosts: Path, ssh_connect, host, port
    ):
        await handler.connect(
            {"ssh_host": host, "ssh_port": port, "ssh_password": "hunter2"},
            device_id="deck-1",
        )

        kwargs = _connect_kwargs(ssh_connect)
        assert (kwargs["host"], kwargs["port"]) == (host, port)

    @pytest.mark.parametrize(
        "host, port",
        [
            ("127.0.0.1", 22),
            ("10.0.0.5", 6379),
            ("odin.local", 22),
            ("deck.local", 6379),
            ("192.168.1.20", 2222),
        ],
    )
    async def test_refuses_a_host_missing_from_known_hosts(
        self, handler: SSHSyncHandler, known_hosts: Path, ssh_connect, host, port
    ):
        with pytest.raises(ValueError, match="not in"):
            await handler.connect(
                {"ssh_host": host, "ssh_port": port, "ssh_password": "hunter2"},
                device_id="deck-1",
            )

        ssh_connect.assert_not_awaited()

    @pytest.mark.parametrize(
        "error",
        [ConnectionRefusedError(), TimeoutError(), asyncssh.ConnectionLost("gone")],
    )
    async def test_a_device_that_does_not_answer_is_unreachable(
        self, handler: SSHSyncHandler, known_hosts: Path, ssh_connect, error
    ):
        ssh_connect.side_effect = error

        with pytest.raises(RemoteUnreachable):
            await handler.connect(
                {"ssh_host": "deck.local", "ssh_password": "hunter2"},
                device_id="deck-1",
            )

    async def test_a_refused_login_is_not_mistaken_for_an_offline_device(
        self, handler: SSHSyncHandler, known_hosts: Path, ssh_connect
    ):
        ssh_connect.side_effect = asyncssh.PermissionDenied("bad password")

        with pytest.raises(asyncssh.PermissionDenied):
            await handler.connect(
                {"ssh_host": "deck.local", "ssh_password": "hunter2"},
                device_id="deck-1",
            )

    @pytest.fixture
    def revoked_known_hosts(self, known_hosts: Path) -> Path:
        known_hosts.write_text(f"@revoked deck.local {HOST_KEY}\n")
        return known_hosts

    async def test_a_revoked_key_does_not_admit_the_host(
        self, handler: SSHSyncHandler, revoked_known_hosts: Path, ssh_connect
    ):
        with pytest.raises(ValueError, match="not in"):
            await handler.connect(
                {"ssh_host": "deck.local", "ssh_password": "hunter2"},
                device_id="deck-1",
            )

        ssh_connect.assert_not_awaited()


async def test_a_password_device_never_signs_in_with_the_servers_own_key(
    handler: SSHSyncHandler, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """The host trusts the server account's key, and the device's password is wrong."""
    own_key = asyncssh.generate_private_key("ssh-ed25519")
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    own_key.write_private_key(home / ".ssh" / "id_ed25519")
    monkeypatch.setenv("HOME", str(home))
    trusted = tmp_path / "authorized_keys"
    trusted.write_bytes(own_key.export_public_key())
    host_key = asyncssh.generate_private_key("ssh-ed25519")

    async with await asyncssh.listen(
        "127.0.0.1", 0, server_host_keys=[host_key], authorized_client_keys=str(trusted)
    ) as server:
        port = server.get_port()
        # What the account's own `ssh` would do.
        async with asyncssh.connect("127.0.0.1", port, known_hosts=None):
            pass
        hosts = tmp_path / "server_known_hosts"
        public = host_key.export_public_key().decode()
        hosts.write_text(f"[127.0.0.1]:{port} {public}")
        monkeypatch.setattr(ssh_handler, "SYNC_SSH_KNOWN_HOSTS_PATH", str(hosts))

        with pytest.raises(asyncssh.PermissionDenied):
            connection = await handler.connect(
                {"ssh_host": "127.0.0.1", "ssh_port": port, "ssh_password": "wrong"},
                device_id="deck-1",
            )
            # The server waits for its connections to end.
            connection.abort()


def test_the_handler_is_created_once(keys_dir: Path):
    get_ssh_sync_handler.cache_clear()
    try:
        assert get_ssh_sync_handler() is get_ssh_sync_handler()
    finally:
        get_ssh_sync_handler.cache_clear()
