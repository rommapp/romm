from fastapi import status
from tests.factories import make_play_session

from models.rom import Rom
from models.user import User


def test_stats_require_authentication(client, rom: Rom):
    response = client.get("/api/stats")

    assert response.status_code == status.HTTP_401_UNAUTHORIZED


def test_stats_for_a_viewer(client, viewer_access_token: str, rom: Rom):
    response = client.get(
        "/api/stats",
        params={"include_platform_stats": True},
        headers={"Authorization": f"Bearer {viewer_access_token}"},
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["ROMS"] == 1


def test_stats_report_the_callers_own_playtime(
    client, access_token: str, admin_user: User, viewer_user: User, rom: Rom
):
    make_play_session(rom, admin_user, 1_500)
    make_play_session(rom, viewer_user, 9_000)
    headers = {"Authorization": f"Bearer {access_token}"}

    totals = client.get("/api/stats", headers=headers).json()
    assert totals["PLAY_TIME_MS"] == 1_500
    assert "PLAY_TIME_BY_PLATFORM" not in totals

    detailed = client.get(
        "/api/stats", params={"include_platform_stats": True}, headers=headers
    ).json()
    assert detailed["PLAY_TIME_BY_PLATFORM"] == {str(rom.platform_id): 1_500}
