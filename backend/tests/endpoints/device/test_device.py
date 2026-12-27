import asyncio
import ipaddress
from unittest.mock import AsyncMock

import pytest
from fastapi import status
from tests.audit_events import recorded_events
from tests.factories import make_device_token, make_platform, make_rom, make_save

from endpoints import device as device_endpoints
from handler.database import db_client_token_handler, db_device_handler
from handler.device_install import device_install_handler
from handler.sync.push_pull import consoles
from handler.sync.push_pull.consoles import ConsoleProbe, ConsoleProfile, ConsoleUser
from models.audit_event import AuditAction
from models.device import Device, SyncMode
from models.user import User


class TestDeviceEndpoints:
    def test_register_device(self, client, access_token: str):
        response = client.post(
            "/api/devices",
            json={
                "name": "Test Device",
                "platform": "android",
                "client": "argosy",
                "client_version": "0.16.0",
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_201_CREATED
        data = response.json()
        assert data["name"] == "Test Device"
        assert "device_id" in data
        assert "created_at" in data

    @pytest.mark.parametrize(
        ("field", "limit"),
        [
            ("name", 255),
            ("hostname", 255),
            ("platform", 50),
            ("client", 50),
            ("client_version", 50),
            ("ip_address", 45),
            ("mac_address", 17),
        ],
    )
    def test_a_field_longer_than_its_column_is_refused(
        self, client, access_token: str, field: str, limit: int
    ):
        headers = {"Authorization": f"Bearer {access_token}"}
        fits = client.post("/api/devices", json={field: "x" * limit}, headers=headers)
        too_long = {field: "x" * (limit + 1)}

        assert fits.status_code == status.HTTP_201_CREATED
        device_url = f"/api/devices/{fits.json()['device_id']}"
        for response in (
            client.post("/api/devices", json=too_long, headers=headers),
            client.put(device_url, json=too_long, headers=headers),
        ):
            assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
            assert response.json()["detail"][0]["loc"] == ["body", field]

    def test_register_device_minimal(self, client, access_token: str):
        response = client.post(
            "/api/devices",
            json={},
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_201_CREATED
        data = response.json()
        assert data["name"] is None
        assert "device_id" in data

    def test_list_devices(self, client, access_token: str, admin_user: User):
        db_device_handler.add_device(
            Device(
                id="test-device-1",
                user_id=admin_user.id,
                name="Device 1",
            )
        )
        db_device_handler.add_device(
            Device(
                id="test-device-2",
                user_id=admin_user.id,
                name="Device 2",
            )
        )

        response = client.get(
            "/api/devices",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert len(data) == 2
        names = [d["name"] for d in data]
        assert "Device 1" in names
        assert "Device 2" in names

    def test_get_device(self, client, access_token: str, admin_user: User):
        device = db_device_handler.add_device(
            Device(
                id="test-device-get",
                user_id=admin_user.id,
                name="Get Test Device",
                platform="linux",
            )
        )

        response = client.get(
            f"/api/devices/{device.id}",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert data["id"] == "test-device-get"
        assert data["name"] == "Get Test Device"
        assert data["platform"] == "linux"

    def test_get_device_not_found(self, client, access_token: str):
        response = client.get(
            "/api/devices/nonexistent-device",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_404_NOT_FOUND

    def test_update_device(self, client, access_token: str, admin_user: User):
        device = db_device_handler.add_device(
            Device(
                id="test-device-update",
                user_id=admin_user.id,
                name="Original Name",
            )
        )

        response = client.put(
            f"/api/devices/{device.id}",
            json={
                "name": "Updated Name",
                "platform": "android",
                "client": "daijishou",
                "client_version": "4.0.0",
                "ip_address": "192.168.1.100",
                "mac_address": "AA:BB:CC:DD:EE:FF",
                "hostname": "my-odin3",
                "sync_enabled": False,
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert data["name"] == "Updated Name"
        assert data["platform"] == "android"
        assert data["client"] == "daijishou"
        assert data["client_version"] == "4.0.0"
        assert data["ip_address"] == "192.168.1.100"
        assert data["mac_address"] == "AA:BB:CC:DD:EE:FF"
        assert data["hostname"] == "my-odin3"
        assert data["sync_enabled"] is False

    def test_delete_device(self, client, access_token: str, admin_user: User):
        device = db_device_handler.add_device(
            Device(
                id="test-device-delete",
                user_id=admin_user.id,
                name="To Delete",
            )
        )

        response = client.delete(
            f"/api/devices/{device.id}",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_204_NO_CONTENT

        get_response = client.get(
            f"/api/devices/{device.id}",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert get_response.status_code == status.HTTP_404_NOT_FOUND

    def test_get_device_exposes_client_device_identifier(
        self, client, access_token: str, admin_user: User
    ):
        device = db_device_handler.add_device(
            Device(
                id="test-device-cid",
                user_id=admin_user.id,
                name="CID Device",
                client_device_identifier="install-uuid-abc123",
            )
        )

        response = client.get(
            f"/api/devices/{device.id}",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        assert response.json()["client_device_identifier"] == "install-uuid-abc123"

    def test_deleting_a_device_closes_its_token_sockets(
        self, mocker, client, access_token: str, admin_user: User
    ):
        device = db_device_handler.add_device(
            Device(id="test-device-sockets", user_id=admin_user.id, name="Handheld")
        )
        token, _ = make_device_token(admin_user, device.id, scopes="devices.read")
        close = mocker.patch.object(
            device_endpoints, "close_client_token_sockets", AsyncMock()
        )

        response = client.delete(
            f"/api/devices/{device.id}",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_204_NO_CONTENT
        close.assert_awaited_once_with([token.id])

    def test_deleting_a_device_drops_its_install_requests(
        self, client, access_token: str, admin_user: User
    ):
        device = db_device_handler.add_device(
            Device(id="test-device-installs", user_id=admin_user.id, name="Handheld")
        )
        install, _ = asyncio.run(
            device_install_handler.create(
                user_id=admin_user.id, device_id=device.id, rom_id=7, file_ids=[1]
            )
        )

        response = client.delete(
            f"/api/devices/{device.id}",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_204_NO_CONTENT
        assert asyncio.run(device_install_handler.get(install.id)) is None
        assert asyncio.run(device_install_handler.list_for_rom(admin_user.id, 7)) == []


class TestDeviceCapabilities:
    def test_registering_stores_the_reported_capabilities(
        self, client, access_token: str, admin_user: User
    ):
        response = client.post(
            "/api/devices",
            json={"name": "Handheld", "capabilities": {"remote_install": True}},
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_201_CREATED
        stored = db_device_handler.get_device(
            device_id=response.json()["device_id"], user_id=admin_user.id
        )
        assert stored is not None
        assert stored.capabilities == {"remote_install": True}

    def test_registering_again_replaces_the_capabilities(
        self, client, access_token: str, admin_user: User
    ):
        body = {"name": "Handheld", "hostname": "thor", "platform": "android"}
        headers = {"Authorization": f"Bearer {access_token}"}
        first = client.post(
            "/api/devices",
            json={**body, "capabilities": {"remote_install": False}},
            headers=headers,
        )

        again = client.post(
            "/api/devices",
            json={**body, "capabilities": {"remote_install": True}},
            headers=headers,
        )

        assert again.status_code == status.HTTP_200_OK
        assert again.json()["device_id"] == first.json()["device_id"]
        stored = db_device_handler.get_device(
            device_id=first.json()["device_id"], user_id=admin_user.id
        )
        assert stored is not None
        assert stored.capabilities == {"remote_install": True}

    def test_updating_replaces_the_capabilities(
        self, client, access_token: str, admin_user: User
    ):
        device = db_device_handler.add_device(
            Device(id="test-device-caps", user_id=admin_user.id, name="Handheld")
        )

        response = client.put(
            f"/api/devices/{device.id}",
            json={"capabilities": {"remote_install": True}},
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        assert response.json()["capabilities"] == {"remote_install": True}

    def test_an_update_without_capabilities_keeps_them(
        self, client, access_token: str, admin_user: User
    ):
        device = db_device_handler.add_device(
            Device(id="test-device-keep-caps", user_id=admin_user.id, name="Handheld")
        )
        headers = {"Authorization": f"Bearer {access_token}"}
        client.put(
            f"/api/devices/{device.id}",
            json={"capabilities": {"remote_install": True}},
            headers=headers,
        )

        response = client.put(
            f"/api/devices/{device.id}",
            json={"name": "Renamed", "client_version": "2.18.0"},
            headers=headers,
        )

        assert response.status_code == status.HTTP_200_OK
        assert response.json()["capabilities"] == {"remote_install": True}
        stored = db_device_handler.get_device(
            device_id=device.id, user_id=admin_user.id
        )
        assert stored is not None
        assert stored.capabilities == {"remote_install": True}

    def test_registering_again_without_capabilities_keeps_them(
        self, client, access_token: str, admin_user: User
    ):
        body = {"name": "Handheld", "hostname": "thor", "platform": "android"}
        headers = {"Authorization": f"Bearer {access_token}"}
        first = client.post(
            "/api/devices",
            json={**body, "capabilities": {"remote_install": True}},
            headers=headers,
        )

        again = client.post("/api/devices", json=body, headers=headers)

        assert again.status_code == status.HTTP_200_OK
        stored = db_device_handler.get_device(
            device_id=first.json()["device_id"], user_id=admin_user.id
        )
        assert stored is not None
        assert stored.capabilities == {"remote_install": True}

    @pytest.mark.parametrize(
        "capabilities",
        [
            {"remote_install": "yes"},
            {"": True},
            {"x" * 65: True},
            {f"flag{i}": True for i in range(33)},
        ],
    )
    def test_rejects_capabilities_that_are_not_named_flags(
        self, client, access_token: str, capabilities
    ):
        response = client.post(
            "/api/devices",
            json={"name": "Handheld", "capabilities": capabilities},
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


class TestDeviceUserIsolation:
    def test_list_devices_only_returns_own_devices(
        self,
        client,
        access_token: str,
        editor_access_token: str,
        admin_user: User,
        editor_user: User,
    ):
        db_device_handler.add_device(
            Device(id="admin-device", user_id=admin_user.id, name="Admin Device")
        )
        db_device_handler.add_device(
            Device(id="editor-device", user_id=editor_user.id, name="Editor Device")
        )

        admin_response = client.get(
            "/api/devices",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert admin_response.status_code == status.HTTP_200_OK
        admin_devices = admin_response.json()
        assert len(admin_devices) == 1
        assert admin_devices[0]["name"] == "Admin Device"

        editor_response = client.get(
            "/api/devices",
            headers={"Authorization": f"Bearer {editor_access_token}"},
        )
        assert editor_response.status_code == status.HTTP_200_OK
        editor_devices = editor_response.json()
        assert len(editor_devices) == 1
        assert editor_devices[0]["name"] == "Editor Device"

    def test_cannot_get_other_users_device(
        self,
        client,
        editor_access_token: str,
        admin_user: User,
    ):
        device = db_device_handler.add_device(
            Device(id="admin-only-device", user_id=admin_user.id, name="Admin Only")
        )

        response = client.get(
            f"/api/devices/{device.id}",
            headers={"Authorization": f"Bearer {editor_access_token}"},
        )
        assert response.status_code == status.HTTP_404_NOT_FOUND

    def test_cannot_update_other_users_device(
        self,
        client,
        editor_access_token: str,
        admin_user: User,
    ):
        device = db_device_handler.add_device(
            Device(id="admin-protected-device", user_id=admin_user.id, name="Protected")
        )

        response = client.put(
            f"/api/devices/{device.id}",
            json={"name": "Hacked Name"},
            headers={"Authorization": f"Bearer {editor_access_token}"},
        )
        assert response.status_code == status.HTTP_404_NOT_FOUND

        original = db_device_handler.get_device(
            device_id=device.id, user_id=admin_user.id
        )
        assert original is not None
        assert original.name == "Protected"

    def test_cannot_delete_other_users_device(
        self,
        client,
        editor_access_token: str,
        admin_user: User,
    ):
        device = db_device_handler.add_device(
            Device(id="admin-nodelete-device", user_id=admin_user.id, name="No Delete")
        )

        response = client.delete(
            f"/api/devices/{device.id}",
            headers={"Authorization": f"Bearer {editor_access_token}"},
        )
        assert response.status_code == status.HTTP_404_NOT_FOUND

        still_exists = db_device_handler.get_device(
            device_id=device.id, user_id=admin_user.id
        )
        assert still_exists is not None


class TestDeviceDuplicateHandling:
    def test_duplicate_mac_address_returns_existing(
        self, client, access_token: str, admin_user: User
    ):
        db_device_handler.add_device(
            Device(
                id="existing-mac-device",
                user_id=admin_user.id,
                name="Existing Device",
                mac_address="AA:BB:CC:DD:EE:FF",
            )
        )

        response = client.post(
            "/api/devices",
            json={
                "name": "New Device",
                "mac_address": "AA:BB:CC:DD:EE:FF",
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert data["device_id"] == "existing-mac-device"
        assert data["name"] == "Existing Device"

    def test_duplicate_hostname_platform_returns_existing(
        self, client, access_token: str, admin_user: User
    ):
        db_device_handler.add_device(
            Device(
                id="existing-hostname-device",
                user_id=admin_user.id,
                name="Existing Device",
                hostname="my-device",
                platform="android",
            )
        )

        response = client.post(
            "/api/devices",
            json={
                "name": "New Device",
                "hostname": "my-device",
                "platform": "android",
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert data["device_id"] == "existing-hostname-device"
        assert data["name"] == "Existing Device"

    def test_duplicate_with_allow_existing_false_returns_409(
        self, client, access_token: str, admin_user: User
    ):
        db_device_handler.add_device(
            Device(
                id="reject-duplicate-device",
                user_id=admin_user.id,
                name="Existing Device",
                mac_address="FF:EE:DD:CC:BB:AA",
            )
        )

        response = client.post(
            "/api/devices",
            json={
                "name": "New Device",
                "mac_address": "FF:EE:DD:CC:BB:AA",
                "allow_existing": False,
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_409_CONFLICT
        data = response.json()["detail"]
        assert data["error"] == "device_exists"
        assert data["device_id"] == "reject-duplicate-device"

    def test_allow_existing_returns_existing_device(
        self, client, access_token: str, admin_user: User
    ):
        existing = db_device_handler.add_device(
            Device(
                id="allow-existing-device",
                user_id=admin_user.id,
                name="Existing Device",
                mac_address="11:22:33:44:55:66",
            )
        )

        response = client.post(
            "/api/devices",
            json={
                "name": "New Device Name",
                "mac_address": "11:22:33:44:55:66",
                "allow_existing": True,
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert data["device_id"] == existing.id
        assert data["name"] == "Existing Device"

    def test_allow_existing_with_reset_syncs(
        self, client, access_token: str, admin_user: User, rom
    ):
        from handler.database import db_device_save_sync_handler

        existing = db_device_handler.add_device(
            Device(
                id="reset-syncs-device",
                user_id=admin_user.id,
                name="Device With Syncs",
                mac_address="77:88:99:AA:BB:CC",
            )
        )

        save = make_save(
            rom,
            admin_user,
            "test.sav",
            file_path="/saves",
            file_size_bytes=100,
        )
        db_device_save_sync_handler.upsert_sync(device_id=existing.id, save_id=save.id)

        sync_before = db_device_save_sync_handler.get_sync(
            device_id=existing.id, save_id=save.id
        )
        assert sync_before is not None

        response = client.post(
            "/api/devices",
            json={
                "mac_address": "77:88:99:AA:BB:CC",
                "allow_existing": True,
                "reset_syncs": True,
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        assert response.json()["device_id"] == existing.id

        sync_after = db_device_save_sync_handler.get_sync(
            device_id=existing.id, save_id=save.id
        )
        assert sync_after is None

    def test_allow_duplicate_creates_new_device(
        self, client, access_token: str, admin_user: User
    ):
        existing = db_device_handler.add_device(
            Device(
                id="original-device",
                user_id=admin_user.id,
                name="Original Device",
                mac_address="DD:EE:FF:00:11:22",
            )
        )

        response = client.post(
            "/api/devices",
            json={
                "name": "Duplicate Install",
                "mac_address": "DD:EE:FF:00:11:22",
                "allow_duplicate": True,
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_201_CREATED
        data = response.json()
        assert data["device_id"] != existing.id
        assert data["name"] == "Duplicate Install"

    def test_no_conflict_without_fingerprint(self, client, access_token: str):
        response1 = client.post(
            "/api/devices",
            json={"name": "Device 1"},
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert response1.status_code == status.HTTP_201_CREATED

        response2 = client.post(
            "/api/devices",
            json={"name": "Device 2"},
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert response2.status_code == status.HTTP_201_CREATED
        assert response1.json()["device_id"] != response2.json()["device_id"]

    def test_hostname_only_no_conflict_without_platform(
        self, client, access_token: str, admin_user: User
    ):
        db_device_handler.add_device(
            Device(
                id="hostname-only-device",
                user_id=admin_user.id,
                name="Existing",
                hostname="my-device",
            )
        )

        response = client.post(
            "/api/devices",
            json={
                "name": "New Device",
                "hostname": "my-device",
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_201_CREATED


class TestSyncConfigMasking:
    def test_ssh_credentials_masked_in_response(
        self, client, access_token: str, admin_user: User
    ):
        db_device_handler.add_device(
            Device(
                id="mask-dev-1",
                user_id=admin_user.id,
                name="SSH Device",
                sync_config={
                    "ssh_host": "192.168.1.100",
                    "ssh_port": 22,
                    "ssh_username": "retro",
                    "ssh_password": "supersecret123",
                    "ssh_key_path": "/home/retro/.ssh/id_rsa",
                    "save_directories": [
                        {"platform_slug": "gba", "path": "/saves/gba"}
                    ],
                },
            )
        )

        response = client.get(
            "/api/devices/mask-dev-1",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        config = response.json()["sync_config"]
        assert config["ssh_host"] == "192.168.1.100"
        assert config["ssh_port"] == 22
        assert config["ssh_username"] == "retro"
        assert config["ssh_password"] == "********"
        assert config["ssh_key_path"] == "********"
        assert config["save_directories"] == [
            {"platform_slug": "gba", "path": "/saves/gba"}
        ]

    def test_null_sync_config_passes_through(
        self, client, access_token: str, admin_user: User
    ):
        db_device_handler.add_device(
            Device(
                id="mask-dev-2",
                user_id=admin_user.id,
                name="No Config Device",
            )
        )

        response = client.get(
            "/api/devices/mask-dev-2",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        assert response.json()["sync_config"] is None

    def test_sync_config_without_sensitive_fields(
        self, client, access_token: str, admin_user: User
    ):
        db_device_handler.add_device(
            Device(
                id="mask-dev-3",
                user_id=admin_user.id,
                sync_config={"ssh_host": "10.0.0.1", "ssh_port": 2222},
            )
        )

        response = client.get(
            "/api/devices/mask-dev-3",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        config = response.json()["sync_config"]
        assert config["ssh_host"] == "10.0.0.1"
        assert config["ssh_port"] == 2222


class TestConsoleDevices:
    @pytest.fixture(autouse=True)
    def console_hosts(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            consoles, "CONSOLE_NETWORKS", (ipaddress.ip_network("192.168.1.0/24"),)
        )

    def _register(self, client, access_token: str, **fields):
        return client.post(
            "/api/devices",
            json={
                "name": "Living room PS3",
                "platform": "PS3",
                "client": "ps3",
                "ip_address": "192.168.1.115",
                "sync_config": {"user_id": "00000001"},
                **fields,
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )

    def test_registers_a_console_as_push_pull_with_checked_settings(
        self, client, access_token: str
    ):
        response = self._register(
            client,
            access_token,
            sync_config={"user_id": "00000001", "extra": "dropped"},
        )

        assert response.status_code == status.HTTP_201_CREATED
        device = db_device_handler.get_device_by_id(response.json()["device_id"])
        assert device is not None
        assert device.sync_mode == SyncMode.PUSH_PULL
        assert device.sync_config == {"ftp_port": 21, "user_id": "00000001"}

    @pytest.mark.parametrize("address", [None, "127.0.0.1", "8.8.8.8", "romm.app"])
    def test_refuses_a_console_off_the_local_network(
        self, client, access_token: str, address: str | None
    ):
        response = self._register(client, access_token, ip_address=address)

        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_refuses_a_user_id_of_another_console(self, client, access_token: str):
        response = self._register(
            client, access_token, sync_config={"user_id": "1cabafc9"}
        )

        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_checks_an_update_against_the_stored_console(
        self, client, access_token: str
    ):
        device_id = self._register(client, access_token).json()["device_id"]

        refused = client.put(
            f"/api/devices/{device_id}",
            json={"ip_address": "8.8.8.8"},
            headers={"Authorization": f"Bearer {access_token}"},
        )
        moved = client.put(
            f"/api/devices/{device_id}",
            json={
                "ip_address": "192.168.1.116",
                "sync_config": {"user_id": "00000002"},
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert refused.status_code == status.HTTP_400_BAD_REQUEST
        assert moved.status_code == status.HTTP_200_OK
        device = db_device_handler.get_device_by_id(device_id)
        assert device is not None
        assert device.ip_address == "192.168.1.116"
        assert device.sync_config == {"ftp_port": 21, "user_id": "00000002"}

    def test_refuses_another_profile_once_the_console_filed_saves(
        self, client, access_token: str, admin_user: User
    ):
        device_id = self._register(client, access_token).json()["device_id"]
        headers = {"Authorization": f"Bearer {access_token}"}
        rom = make_rom(make_platform("ps3"), "Far Cry 3")
        make_save(rom, admin_user, "save.zip", origin_device_id=device_id)

        refused = client.put(
            f"/api/devices/{device_id}",
            json={"sync_config": {"user_id": "00000002"}},
            headers=headers,
        )
        moved = client.put(
            f"/api/devices/{device_id}",
            json={"ip_address": "192.168.1.116"},
            headers=headers,
        )

        assert refused.status_code == status.HTTP_400_BAD_REQUEST
        assert moved.status_code == status.HTTP_200_OK
        device = db_device_handler.get_device_by_id(device_id)
        assert device is not None and device.sync_config is not None
        assert device.sync_config["user_id"] == "00000001"

    def test_renaming_a_console_skips_the_console_checks(
        self, client, access_token: str, admin_user: User
    ):
        device = db_device_handler.add_device(
            Device(
                id="ps3-legacy",
                user_id=admin_user.id,
                client="ps3",
                ip_address="8.8.8.8",
            )
        )

        response = client.put(
            f"/api/devices/{device.id}",
            json={"name": "Renamed"},
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK


PUSH_PULL_CONFIG = {
    "ssh_host": "deck.local",
    "save_directories": [{"platform_slug": "gba", "path": "/saves/gba/"}],
}


class TestPushPullSyncConfig:
    def test_registering_stores_the_checked_settings(
        self, client, access_token: str, admin_user: User
    ):
        response = client.post(
            "/api/devices",
            json={"sync_mode": "push_pull", "sync_config": PUSH_PULL_CONFIG},
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_201_CREATED
        device = db_device_handler.get_device_by_id(response.json()["device_id"])
        assert device is not None and device.sync_config is not None
        assert device.sync_config["ssh_port"] == 22
        assert device.sync_config["save_directories"][0]["path"] == "/saves/gba"

    @pytest.mark.parametrize(
        "sync_config",
        [None, {"ssh_host": "deck.local"}, {**PUSH_PULL_CONFIG, "ssh_port": "ssh"}],
    )
    def test_registering_refuses_invalid_settings(
        self, client, access_token: str, sync_config
    ):
        response = client.post(
            "/api/devices",
            json={"sync_mode": "push_pull", "sync_config": sync_config},
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "push-pull settings" in response.json()["detail"]

    def test_other_sync_modes_keep_their_settings_as_sent(
        self, client, access_token: str
    ):
        response = client.post(
            "/api/devices",
            json={"sync_mode": "api", "sync_config": {"anything": True}},
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_201_CREATED
        device = db_device_handler.get_device_by_id(response.json()["device_id"])
        assert device is not None and device.sync_config == {"anything": True}

    def test_switching_to_push_pull_checks_the_stored_settings(
        self, client, access_token: str, admin_user: User
    ):
        db_device_handler.add_device(
            Device(id="pp-switch", user_id=admin_user.id, sync_config={"x": 1})
        )

        response = client.put(
            "/api/devices/pp-switch",
            json={"sync_mode": "push_pull"},
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_updating_the_settings_of_a_push_pull_device_checks_them(
        self, client, access_token: str, admin_user: User
    ):
        db_device_handler.add_device(
            Device(
                id="pp-edit",
                user_id=admin_user.id,
                sync_mode=SyncMode.PUSH_PULL,
                sync_config=PUSH_PULL_CONFIG,
            )
        )
        headers = {"Authorization": f"Bearer {access_token}"}

        refused = client.put(
            "/api/devices/pp-edit",
            json={"sync_config": {"ssh_host": "deck.local"}},
            headers=headers,
        )
        accepted = client.put(
            "/api/devices/pp-edit",
            json={"sync_config": {**PUSH_PULL_CONFIG, "ssh_port": 2222}},
            headers=headers,
        )

        assert refused.status_code == status.HTTP_400_BAD_REQUEST
        assert accepted.status_code == status.HTTP_200_OK
        device = db_device_handler.get_device_by_id("pp-edit")
        assert device is not None and device.sync_config is not None
        assert device.sync_config["ssh_port"] == 2222


class TestDeviceTokenBinding:
    @pytest.fixture
    def devices(self, admin_user: User) -> tuple[Device, Device]:
        own = db_device_handler.add_device(
            Device(id="bound-dev", user_id=admin_user.id, name="Handheld")
        )
        other = db_device_handler.add_device(
            Device(id="other-dev", user_id=admin_user.id, name="TV box")
        )
        return own, other

    @pytest.fixture
    def bound_headers(
        self, admin_user: User, devices: tuple[Device, Device]
    ) -> dict[str, str]:
        _, raw_token = make_device_token(admin_user, devices[0].id)
        return {"Authorization": f"Bearer {raw_token}"}

    def test_lists_only_its_own_device(self, client, bound_headers):
        response = client.get("/api/devices", headers=bound_headers)

        assert response.status_code == status.HTTP_200_OK
        assert [d["id"] for d in response.json()] == ["bound-dev"]

    def test_reads_and_updates_its_own_device(self, client, bound_headers):
        response = client.get("/api/devices/bound-dev", headers=bound_headers)
        assert response.status_code == status.HTTP_200_OK

        response = client.put(
            "/api/devices/bound-dev", json={"name": "Renamed"}, headers=bound_headers
        )
        assert response.status_code == status.HTTP_200_OK

    @pytest.mark.parametrize(
        "method, body",
        [
            ("get", None),
            ("put", {"sync_config": {"ssh_host": "10.0.0.1"}}),
            ("delete", None),
        ],
    )
    def test_another_device_is_not_found(
        self, client, bound_headers, method: str, body
    ):
        kwargs = {"json": body} if body else {}
        response = client.request(
            method, "/api/devices/other-dev", headers=bound_headers, **kwargs
        )

        assert response.status_code == status.HTTP_404_NOT_FOUND
        other = db_device_handler.get_device_by_id("other-dev")
        assert other is not None
        assert other.sync_config is None

    def test_an_unbound_session_still_reaches_every_device(
        self, client, access_token: str, devices
    ):
        response = client.get(
            "/api/devices", headers={"Authorization": f"Bearer {access_token}"}
        )

        assert {d["id"] for d in response.json()} >= {"bound-dev", "other-dev"}

    def test_registering_another_devices_fingerprint_leaves_it_alone(
        self, client, bound_headers, devices
    ):
        other = devices[1]
        db_device_handler.update_device(
            device_id=other.id,
            user_id=other.user_id,
            data={"mac_address": "AA:BB:CC:DD:EE:FF"},
        )

        response = client.post(
            "/api/devices",
            json={
                "mac_address": "AA:BB:CC:DD:EE:FF",
                "capabilities": {"remote_install": True},
            },
            headers=bound_headers,
        )

        assert response.status_code == status.HTTP_201_CREATED
        assert response.json()["device_id"] != other.id
        stored = db_device_handler.get_device_by_id(other.id)
        assert stored is not None
        assert stored.capabilities is None

    def test_deleting_a_device_revokes_its_tokens(
        self, client, access_token: str, admin_user: User, devices
    ):
        token, raw_token = make_device_token(admin_user, devices[0].id)

        response = client.delete(
            "/api/devices/bound-dev",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_204_NO_CONTENT
        assert db_client_token_handler.get_token(token.id) is None
        response = client.get(
            "/api/devices", headers={"Authorization": f"Bearer {raw_token}"}
        )
        assert response.status_code == status.HTTP_401_UNAUTHORIZED
        revokes = [
            event
            for event in recorded_events()
            if event.action == AuditAction.CLIENT_TOKEN_REVOKE
        ]
        assert [event.target_id for event in revokes] == [str(token.id)]

    def test_the_database_deletes_a_devices_tokens_with_it(
        self, admin_user: User, devices
    ):
        token, _ = make_device_token(admin_user, devices[0].id)

        db_device_handler.delete_device(device_id="bound-dev", user_id=admin_user.id)

        assert db_client_token_handler.get_token(token.id) is None


class TestConsoleProbe:
    @pytest.fixture(autouse=True)
    def console_hosts(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            consoles, "CONSOLE_NETWORKS", (ipaddress.ip_network("192.168.1.0/24"),)
        )

    @pytest.fixture
    def probed(self, monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, int]]:
        calls: list[tuple[str, str, int]] = []

        async def probe(profile: ConsoleProfile, host: str, port: int) -> ConsoleProbe:
            calls.append((profile.client, host, port))
            return ConsoleProbe(
                reachable=True, is_ftp=True, users=[ConsoleUser("00000001", "Fil2k")]
            )

        monkeypatch.setattr(device_endpoints, "probe_console", probe)
        return calls

    def test_lists_the_console_users(
        self, client, access_token: str, probed: list[tuple[str, str, int]]
    ):
        response = client.post(
            "/api/devices/console-probe",
            json={"client": "ps4", "ip_address": "192.168.1.116"},
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        assert response.json() == {
            "reachable": True,
            "is_ftp": True,
            "users": [{"id": "00000001", "name": "Fil2k"}],
        }
        assert probed == [("ps4", "192.168.1.116", 2121)]

    def test_uses_the_given_port(
        self, client, access_token: str, probed: list[tuple[str, str, int]]
    ):
        client.post(
            "/api/devices/console-probe",
            json={"client": "ps3", "ip_address": "192.168.1.20", "ftp_port": 2121},
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert probed == [("ps3", "192.168.1.20", 2121)]

    @pytest.mark.parametrize(
        "address", ["10.0.0.5", "127.0.0.1", "8.8.8.8", "romm.app"]
    )
    def test_refuses_an_address_outside_sync_console_hosts(
        self,
        client,
        access_token: str,
        probed: list[tuple[str, str, int]],
        address: str,
    ):
        response = client.post(
            "/api/devices/console-probe",
            json={"client": "ps3", "ip_address": address},
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "SYNC_CONSOLE_HOSTS" in response.json()["detail"]
        assert probed == []

    def test_refuses_a_client_that_is_not_a_console(
        self, client, access_token: str, probed: list[tuple[str, str, int]]
    ):
        response = client.post(
            "/api/devices/console-probe",
            json={"client": "retroarch", "ip_address": "192.168.1.116"},
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
        assert probed == []
