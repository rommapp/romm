"""SSH connections to push-pull devices.

SSH keys are expected to be pre-mounted on the server (e.g. via Docker volume)
at the path configured by SYNC_SSH_KEYS_PATH, one per device, named
{SYNC_SSH_KEYS_PATH}/{device_id}.pem.
"""

from __future__ import annotations

import asyncio
import functools
import ipaddress
from pathlib import Path
from typing import Any

import asyncssh
from anyio import Path as AnyioPath

from config import SYNC_SSH_KEYS_PATH, SYNC_SSH_KNOWN_HOSTS_PATH
from handler.sync.push_pull.remote import RemoteUnreachable
from logger.logger import log

CONNECT_TIMEOUT_SECONDS = 15


def _is_known_host(known_hosts: asyncssh.SSHKnownHosts, host: str, port: int) -> bool:
    """Whether known_hosts trusts a key, a CA, or a certificate for this host and port."""
    try:
        addr = str(ipaddress.ip_address(host))
    except ValueError:
        addr = ""
    if port and port != asyncssh.constants.DEFAULT_PORT:
        # match() falls back to the bare host entry, which would admit every port.
        names = dict.fromkeys(name for name in (host, addr) if name)
        lookups = [(f"[{name}]:{port}", "") for name in names]
    else:
        lookups = [(host, addr)]
    for name, address in lookups:
        host_keys, ca_keys, _, x509_certs, _, x509_subjects, _ = known_hosts.match(
            name, address, None
        )
        if host_keys or ca_keys or x509_certs or x509_subjects:
            return True
    return False


class SSHSyncHandler:
    """Opens SSH connections to push-pull devices.

    SSH keys are expected to be pre-mounted on the server filesystem at
    SYNC_SSH_KEYS_PATH, as {keys_path}/{device_id}.pem.
    """

    def __init__(self) -> None:
        self.keys_path = Path(SYNC_SSH_KEYS_PATH)
        try:
            self.keys_path.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise RuntimeError(
                f"SSH keys directory {self.keys_path} is not writable ({e}). "
                "Mount a writable volume at this path, or set SYNC_SSH_KEYS_PATH "
                "to a writable location, to use push-pull sync."
            ) from e

    def _resolve_key_path(self, device_id: str) -> str | None:
        """The device's own key, {keys_path}/{device_id}.pem, if one is mounted."""
        # Never a path from sync_config: device owners edit it, and it would
        # let them sign in with a key mounted for someone else's device.
        key_path = self.keys_path / f"{device_id}.pem"
        if not device_id or key_path.parent != self.keys_path:
            return None
        return str(key_path) if key_path.is_file() else None

    async def connect(
        self, sync_config: dict[str, Any], device_id: str | None = None
    ) -> asyncssh.SSHClientConnection:
        """Establish an SSH connection using device sync_config.

        Authenticates with the device's key, {SYNC_SSH_KEYS_PATH}/{device_id}.pem,
        when one is mounted, and otherwise with ssh_password.

        sync_config should contain:
            - ssh_host: hostname or IP
            - ssh_port: port (default 22)
            - ssh_username: username
            - ssh_password: password (optional, used when no key is mounted)
        """
        host = sync_config["ssh_host"]
        port = sync_config.get("ssh_port", 22)
        username = sync_config.get("ssh_username", "root")

        if not await AnyioPath(SYNC_SSH_KNOWN_HOSTS_PATH).is_file():
            raise FileNotFoundError(
                f"SSH known_hosts file not found at {SYNC_SSH_KNOWN_HOSTS_PATH}. "
                "Mount a known_hosts file or set SYNC_SSH_KNOWN_HOSTS_PATH."
            )
        # Device owners pick ssh_host, so the admin's known_hosts is also the
        # allowlist. Refusing before any TCP connect stops them probing the network.
        known_hosts = await asyncio.to_thread(
            asyncssh.read_known_hosts, SYNC_SSH_KNOWN_HOSTS_PATH
        )
        if not _is_known_host(known_hosts, host, port):
            raise ValueError(
                f"SSH host {host} port {port} is not in {SYNC_SSH_KNOWN_HOSTS_PATH}. "
                "Add its host key there (as [host]:port for a port other than 22)."
            )

        connect_kwargs: dict[str, Any] = {
            "host": host,
            "port": port,
            "username": username,
            "known_hosts": known_hosts,
            "connect_timeout": CONNECT_TIMEOUT_SECONDS,
            # Device owners pick the host, so the server account's own SSH config,
            # keys, agent and tickets are never offered, only what is set below.
            "config": None,
            "client_keys": None,
            "agent_path": None,
            "host_based_auth": False,
            "gss_kex": False,
            "gss_auth": False,
        }

        if sync_config.get("ssh_key_path"):
            log.warning(
                f"Ignoring ssh_key_path for device {device_id}; mount its key at "
                f"{self.keys_path}/{device_id}.pem instead"
            )
        key_path = self._resolve_key_path(device_id or "")
        if key_path:
            connect_kwargs["client_keys"] = [key_path]
        elif sync_config.get("ssh_password"):
            connect_kwargs["password"] = sync_config["ssh_password"]
        else:
            raise ValueError(
                f"No SSH authentication method available for {host}. "
                f"Mount a key at {self.keys_path}/{device_id}.pem or "
                "provide ssh_password in sync_config."
            )

        log.info(f"Connecting to {username}@{host}:{port}")
        try:
            return await asyncssh.connect(**connect_kwargs)
        except (OSError, asyncssh.ConnectionLost, TimeoutError) as exc:
            raise RemoteUnreachable(f"{host} port {port}: {exc}") from exc


@functools.cache
def get_ssh_sync_handler() -> SSHSyncHandler:
    """Lazily instantiate the SSH sync handler on first use.

    Deferred so that startup doesn't fail when push-pull sync is unconfigured
    or the keys directory is not writable. The handler raises a clear error
    at call time if the directory cannot be created.
    """
    return SSHSyncHandler()
