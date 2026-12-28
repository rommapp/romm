"""Note responses: author identity, deletion and search."""

from typing import Any

import pytest
from fastapi import status
from fastapi.testclient import TestClient
from tests.auth_helpers import bearer

from models.rom import ROM_NOTE_TITLE_MAX_LENGTH, Rom
from models.user import User


def test_note_responses_carry_author_identity(
    client: TestClient, access_token: str, rom: Rom, admin_user: User
):
    created = client.post(
        f"/api/roms/{rom.id}/notes",
        headers=bearer(access_token),
        json={
            "title": "Route order",
            "content": "Third phase first",
            "is_public": True,
        },
    )
    assert created.status_code == status.HTTP_200_OK

    listed = client.get(f"/api/roms/{rom.id}/notes", headers=bearer(access_token))
    assert listed.status_code == status.HTTP_200_OK

    notes = listed.json()
    assert [n["id"] for n in notes] == [created.json()["id"]]
    assert notes[0]["username"] == admin_user.username
    assert notes[0]["user_avatar_path"] == admin_user.avatar_path
    assert notes[0]["user_updated_at"] is not None

    detailed = client.get(f"/api/roms/{rom.id}", headers=bearer(access_token))
    assert detailed.status_code == status.HTTP_200_OK
    all_user_notes = detailed.json()["all_user_notes"]
    assert [n["id"] for n in all_user_notes] == [created.json()["id"]]
    assert all_user_notes[0]["username"] == admin_user.username


def test_delete_note_removes_it_once(client: TestClient, access_token: str, rom: Rom):
    created = client.post(
        f"/api/roms/{rom.id}/notes",
        headers=bearer(access_token),
        json={"title": "Scratch", "content": "Temp", "is_public": False},
    )
    note_id = created.json()["id"]
    url = f"/api/roms/{rom.id}/notes/{note_id}"

    deleted = client.delete(url, headers=bearer(access_token))
    assert deleted.status_code == status.HTTP_200_OK
    listed = client.get(f"/api/roms/{rom.id}/notes", headers=bearer(access_token))
    assert listed.json() == []

    # Nothing left to match, so the handler reports no rows deleted.
    again = client.delete(url, headers=bearer(access_token))
    assert again.status_code == status.HTTP_404_NOT_FOUND


def test_note_search_matches_wildcards_literally(
    client: TestClient, access_token: str, rom: Rom
):
    for title in ("100% run", "1000 coins"):
        client.post(
            f"/api/roms/{rom.id}/notes",
            headers=bearer(access_token),
            json={"title": title, "content": "", "is_public": False},
        )

    def search(term: str) -> list[str]:
        listed = client.get(
            f"/api/roms/{rom.id}/notes",
            headers=bearer(access_token),
            params={"search": term},
        )
        return sorted(n["title"] for n in listed.json())

    assert search("100%") == ["100% run"]
    assert search("1_0") == []


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"title": None},
        {"title": ["a"]},
        {"title": "a" * (ROM_NOTE_TITLE_MAX_LENGTH + 1)},
        {"title": "a", "content": None},
        {"title": "a", "tags": 5},
    ],
)
def test_a_malformed_note_is_refused(
    client: TestClient, access_token: str, rom: Rom, body: dict[str, Any]
):
    response = client.post(
        f"/api/roms/{rom.id}/notes", headers=bearer(access_token), json=body
    )

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


def test_a_note_edit_changes_only_what_it_names(
    client: TestClient, access_token: str, rom: Rom
):
    url = f"/api/roms/{rom.id}/notes"
    headers = bearer(access_token)
    note = {"title": "Route", "content": "North", "is_public": True, "tags": ["map"]}
    created = client.post(url, headers=headers, json=note).json()
    url += f"/{created['id']}"

    edited = client.put(url, headers=headers, json={"content": "South", "id": 0})
    refused = client.put(url, headers=headers, json={"title": None})

    assert {k: edited.json()[k] for k in note} == note | {"content": "South"}
    assert edited.json()["id"] == created["id"]
    assert refused.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
