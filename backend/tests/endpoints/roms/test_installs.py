import asyncio

from fastapi import status
from fastapi.testclient import TestClient
from pytest_mock import MockerFixture
from tests.auth_helpers import hide

from endpoints.responses.device.install import InstallRequestSchema
from endpoints.roms import installs
from handler.device_install import device_install_handler
from models.permission import PermEntity
from models.rom import Rom
from models.user import User


def _queue(user: User, rom: Rom, device_id: str) -> InstallRequestSchema:
    request, _ = asyncio.run(
        device_install_handler.create(
            user_id=user.id, device_id=device_id, rom_id=rom.id, file_ids=[1]
        )
    )
    return request


class TestRomInstalls:
    def test_lists_the_callers_requests_for_the_rom(
        self, client: TestClient, headers: dict[str, str], admin_user: User, rom: Rom
    ) -> None:
        first = _queue(admin_user, rom, "dev-1")
        second = _queue(admin_user, rom, "dev-2")

        response = client.get(f"/api/roms/{rom.id}/installs", headers=headers)

        assert response.status_code == status.HTTP_200_OK
        assert [r["id"] for r in response.json()] == [first.id, second.id]

    def test_another_users_requests_are_not_listed(
        self,
        client: TestClient,
        editor_headers: dict[str, str],
        admin_user: User,
        rom: Rom,
    ) -> None:
        _queue(admin_user, rom, "dev-1")

        response = client.get(f"/api/roms/{rom.id}/installs", headers=editor_headers)

        assert response.status_code == status.HTTP_200_OK
        assert response.json() == []

    def test_an_ended_request_is_not_listed(
        self, client: TestClient, headers: dict[str, str], admin_user: User, rom: Rom
    ) -> None:
        request = _queue(admin_user, rom, "dev-1")
        asyncio.run(device_install_handler.cancel(request.id))

        response = client.get(f"/api/roms/{rom.id}/installs", headers=headers)

        assert response.status_code == status.HTTP_200_OK
        assert response.json() == []

    def test_a_hidden_rom_is_not_found(
        self,
        client: TestClient,
        editor_headers: dict[str, str],
        editor_user: User,
        rom: Rom,
    ) -> None:
        hide(PermEntity.ROMS, rom.id, user_id=editor_user.id)

        response = client.get(f"/api/roms/{rom.id}/installs", headers=editor_headers)

        assert response.status_code == status.HTTP_404_NOT_FOUND

    def test_is_not_found_while_disabled(
        self,
        mocker: MockerFixture,
        client: TestClient,
        headers: dict[str, str],
        rom: Rom,
    ) -> None:
        mocker.patch.object(installs, "DEVICE_INSTALL_ENABLED", False)

        response = client.get(f"/api/roms/{rom.id}/installs", headers=headers)

        assert response.status_code == status.HTTP_404_NOT_FOUND
