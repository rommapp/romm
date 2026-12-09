"""End-to-end checks for admin-driven visibility (hiding) and delete enforcement.

Proves the fine permission layer is actually wired into the endpoints: hidden
platforms/roms disappear from lists and 404 on detail, the platform hide cascades
to its roms, admins are unaffected, and delete requires a delete grant even when
the coarse write scope is present.
"""

from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from fastapi import status
from fastapi.testclient import TestClient
from tests.auth_helpers import hide, user_headers
from tests.factories import make_platform, make_rom, make_save, make_state

from endpoints import roms as rom_endpoints
from endpoints.roms import walkthrough as walkthrough_endpoints
from handler.auth.rom_visibility import UNRESTRICTED
from handler.database import (
    db_collection_handler,
    db_device_handler,
    db_play_session_handler,
    db_rom_handler,
    db_user_handler,
)
from handler.database.base_handler import sync_session
from handler.filesystem import fs_resource_handler
from models.collection import Collection, SmartCollection
from models.device import Device
from models.permission import (
    PermAction,
    PermEntity,
    PermissionGroup,
    PermissionGroupGrant,
)
from models.platform import Platform
from models.play_session import PlaySession
from models.rom import Rom, RomFile, RomFileCategory
from models.user import User
from utils.gamelist_exporter import GamelistExporter
from utils.pegasus_exporter import PegasusExporter


def _make_group(name: str, grants: list[tuple[PermEntity, PermAction, bool]]) -> int:
    with sync_session.begin() as s:
        group = PermissionGroup(name=name)
        s.add(group)
        s.flush()
        gid = group.id
        for entity, action, own_only in grants:
            s.add(
                PermissionGroupGrant(
                    group_id=gid, entity=entity, action=action, own_only=own_only
                )
            )
    return gid


@pytest.fixture(autouse=True)
def _cleanup_non_system_groups() -> Iterator[None]:
    # HiddenEntity user rows cascade when clear_database deletes users; only the
    # non-system groups created here need explicit cleanup.
    yield
    with sync_session.begin() as s:
        s.query(PermissionGroup).filter(PermissionGroup.system_key.is_(None)).delete(
            synchronize_session="evaluate"
        )


def test_hidden_platform_excluded_from_list_but_visible_to_admin(
    client: TestClient, viewer_user: User, admin_user: User, platform: Platform
) -> None:
    hide(PermEntity.PLATFORMS, platform.id, user_id=viewer_user.id)

    viewer_ids = [
        p["id"]
        for p in client.get("/api/platforms", headers=user_headers(viewer_user)).json()
    ]
    assert platform.id not in viewer_ids

    admin_ids = [
        p["id"]
        for p in client.get("/api/platforms", headers=user_headers(admin_user)).json()
    ]
    assert platform.id in admin_ids


def test_a_hide_reaches_the_cached_gallery(
    client: TestClient, admin_user: User, viewer_user: User, rom: Rom
) -> None:
    # The unscoped listing caches the user's id index.
    listing = client.get("/api/roms", headers=user_headers(viewer_user)).json()
    assert rom.id in listing["rom_id_index"]

    hidden = client.post(
        "/api/permissions/hidden",
        headers=user_headers(admin_user),
        json={"entity": "roms", "entity_id": rom.id, "user_id": viewer_user.id},
    )
    assert hidden.status_code == status.HTTP_200_OK

    listing = client.get("/api/roms", headers=user_headers(viewer_user)).json()
    assert rom.id not in listing["rom_id_index"]


def test_hidden_platform_detail_is_404_masked(
    client: TestClient, viewer_user: User, platform: Platform
) -> None:
    hide(PermEntity.PLATFORMS, platform.id, user_id=viewer_user.id)
    resp = client.get(
        f"/api/platforms/{platform.id}", headers=user_headers(viewer_user)
    )
    assert resp.status_code == status.HTTP_404_NOT_FOUND


def test_hidden_rom_excluded_and_detail_404(
    client: TestClient, viewer_user: User, rom: Rom
) -> None:
    hide(PermEntity.ROMS, rom.id, user_id=viewer_user.id)

    listing = client.get("/api/roms", headers=user_headers(viewer_user)).json()
    assert rom.id not in listing["rom_id_index"]

    detail = client.get(f"/api/roms/{rom.id}", headers=user_headers(viewer_user))
    assert detail.status_code == status.HTTP_404_NOT_FOUND


def test_hidden_rom_is_dropped_from_a_smart_collection_and_its_count(
    client: TestClient, viewer_user: User, admin_user: User, rom: Rom, second_rom: Rom
) -> None:
    smart = db_collection_handler.add_smart_collection(
        SmartCollection(
            name="Everything",
            description="",
            user_id=admin_user.id,
            is_public=True,
            filter_criteria={"platform_ids": [rom.platform_id]},
        )
    )
    db_collection_handler.refresh_smart_collection(smart.id)
    hide(PermEntity.ROMS, rom.id, user_id=viewer_user.id)

    resp = client.get(
        f"/api/collections/smart/{smart.id}", headers=user_headers(viewer_user)
    )

    assert resp.status_code == status.HTTP_200_OK
    body = resp.json()
    assert body["rom_ids"] == [second_rom.id]
    assert body["rom_count"] == 1


def test_hidden_rom_is_left_out_of_its_platforms_counts(
    client: TestClient, viewer_user: User, admin_user: User, platform: Platform
) -> None:
    make_rom(platform, "shown", fs_size_bytes=100)
    hidden = make_rom(platform, "hidden", fs_size_bytes=50)
    hide(PermEntity.ROMS, hidden.id, user_id=viewer_user.id)

    detail = client.get(
        f"/api/platforms/{platform.id}", headers=user_headers(viewer_user)
    ).json()
    listed = next(
        p
        for p in client.get("/api/platforms", headers=user_headers(viewer_user)).json()
        if p["id"] == platform.id
    )
    admin = client.get(
        f"/api/platforms/{platform.id}", headers=user_headers(admin_user)
    ).json()

    for body in (detail, listed):
        assert (body["rom_count"], body["fs_size_bytes"]) == (1, 100)
    assert (admin["rom_count"], admin["fs_size_bytes"]) == (2, 150)


def test_platform_update_answers_with_the_editors_counts(
    client: TestClient, editor_user: User, platform: Platform
) -> None:
    make_rom(platform, "shown", fs_size_bytes=100)
    hidden = make_rom(platform, "hidden", fs_size_bytes=50)
    hide(PermEntity.ROMS, hidden.id, user_id=editor_user.id)

    response = client.put(
        f"/api/platforms/{platform.id}",
        headers=user_headers(editor_user),
        json={"custom_name": "Renamed"},
    )

    assert response.status_code == status.HTTP_200_OK
    body = response.json()
    assert (body["rom_count"], body["fs_size_bytes"]) == (1, 100)


def test_supported_platforms_count_only_visible_roms(
    client: TestClient, viewer_user: User
) -> None:
    shown = make_platform("n64")
    make_rom(shown, "shown", fs_size_bytes=100)
    hide(
        PermEntity.ROMS,
        make_rom(shown, "hidden", fs_size_bytes=50).id,
        user_id=viewer_user.id,
    )
    hidden_platform = make_platform("snes")
    make_rom(hidden_platform, "on a hidden platform")
    hide(PermEntity.PLATFORMS, hidden_platform.id, user_id=viewer_user.id)

    supported = {
        p["slug"]: p
        for p in client.get(
            "/api/platforms/supported", headers=user_headers(viewer_user)
        ).json()
    }

    assert (supported["n64"]["rom_count"], supported["n64"]["fs_size_bytes"]) == (
        1,
        100,
    )
    assert (supported["snes"]["id"], supported["snes"]["rom_count"]) == (-1, 0)


def test_retroarch_skips_a_platform_whose_roms_are_all_hidden(
    client: TestClient, editor_user: User, rom: Rom, platform: Platform
) -> None:
    hide(PermEntity.ROMS, rom.id, user_id=editor_user.id)
    auth = ("test_editor", "test_editor_password")

    listing = client.request("PROPFIND", "/api/sync/retroarch/roms/", auth=auth)
    folder = client.request(
        "PROPFIND", f"/api/sync/retroarch/roms/{platform.fs_slug}/", auth=auth
    )

    assert listing.status_code == 207
    assert f"/roms/{platform.fs_slug}/" not in listing.text
    assert folder.status_code == status.HTTP_404_NOT_FOUND


def test_platform_with_only_hidden_roms_counts_none(
    client: TestClient, viewer_user: User, platform: Platform
) -> None:
    hidden = make_rom(platform, "hidden", fs_size_bytes=50)
    hide(PermEntity.ROMS, hidden.id, user_id=viewer_user.id)

    body = client.get(
        f"/api/platforms/{platform.id}", headers=user_headers(viewer_user)
    ).json()

    assert (body["rom_count"], body["fs_size_bytes"]) == (0, 0)


def _rom_with_cover(platform: Platform, name: str, **overrides: Any) -> Rom:
    rom = make_rom(platform, name, **overrides)
    return db_rom_handler.update_rom(
        rom.id,
        {
            "path_cover_s": f"{rom.fs_resources_path}/cover/small.png",
            "path_cover_l": f"{rom.fs_resources_path}/cover/big.png",
        },
    )


def _cover_rom_ids(body: dict[str, Any]) -> tuple[Any, ...]:
    """The rom ids in a collection's small and large cover URLs, sorted."""
    return tuple(
        sorted(int(url.split("/")[-3]) for url in body[key])
        for key in ("path_covers_small", "path_covers_large")
    )


def test_hidden_rom_is_dropped_from_a_collections_covers(
    client: TestClient, viewer_user: User, admin_user: User, platform: Platform
) -> None:
    shown = _rom_with_cover(platform, "shown")
    hidden = _rom_with_cover(platform, "hidden")
    collection = db_collection_handler.add_collection(
        Collection(name="Mixed", description="", user_id=admin_user.id, is_public=True),
        visibility=UNRESTRICTED,
    )
    db_collection_handler.add_roms_to_collection(
        collection.id, [shown.id, hidden.id], visibility=UNRESTRICTED
    )
    hide(PermEntity.ROMS, hidden.id, user_id=viewer_user.id)

    detail = client.get(
        f"/api/collections/{collection.id}", headers=user_headers(viewer_user)
    ).json()
    listed = next(
        c
        for c in client.get(
            "/api/collections", headers=user_headers(viewer_user)
        ).json()
        if c["id"] == collection.id
    )

    for body in (detail, listed):
        assert _cover_rom_ids(body) == ([shown.id], [shown.id])


def test_hidden_rom_is_dropped_from_a_smart_collections_covers(
    client: TestClient, viewer_user: User, admin_user: User, platform: Platform
) -> None:
    shown = _rom_with_cover(platform, "shown")
    hidden = _rom_with_cover(platform, "hidden")
    smart = db_collection_handler.add_smart_collection(
        SmartCollection(
            name="Everything",
            description="",
            user_id=admin_user.id,
            is_public=True,
            filter_criteria={"platform_ids": [platform.id]},
        )
    )
    db_collection_handler.refresh_smart_collection(smart.id)
    hide(PermEntity.ROMS, hidden.id, user_id=viewer_user.id)

    body = client.get(
        f"/api/collections/smart/{smart.id}", headers=user_headers(viewer_user)
    ).json()

    assert _cover_rom_ids(body) == ([shown.id], [shown.id])


def test_hidden_rom_is_dropped_from_a_virtual_collections_covers(
    client: TestClient, viewer_user: User, platform: Platform
) -> None:
    roms = [
        _rom_with_cover(platform, name, manual_metadata={"franchises": ["Grow"]})
        for name in ("first", "second", "third")
    ]
    hide(PermEntity.ROMS, roms[0].id, user_id=viewer_user.id)

    body = next(
        c
        for c in client.get(
            "/api/collections/virtual?type=franchise", headers=user_headers(viewer_user)
        ).json()
        if c["name"] == "Grow"
    )

    visible = sorted(rom.id for rom in roms[1:])
    assert _cover_rom_ids(body) == (visible, visible)


def _member_ids(collection_id: int) -> set[Any]:
    collection = db_collection_handler.get_collection(
        collection_id, visibility=UNRESTRICTED
    )
    assert collection is not None
    return set(collection.rom_ids)


def test_hidden_rom_cannot_be_added_to_a_collection(
    client: TestClient, viewer_user: User, platform: Platform
) -> None:
    hidden = _rom_with_cover(platform, "hidden")
    own = db_collection_handler.add_collection(
        Collection(name="Mine", description="", user_id=viewer_user.id),
        visibility=UNRESTRICTED,
    )
    hide(PermEntity.ROMS, hidden.id, user_id=viewer_user.id)

    body = client.post(
        f"/api/collections/{own.id}/roms",
        headers=user_headers(viewer_user),
        json={"rom_ids": [hidden.id]},
    ).json()

    assert body["rom_ids"] == []
    assert _cover_rom_ids(body) == ([], [])
    assert _member_ids(own.id) == set()


def test_hidden_member_survives_a_collection_update(
    client: TestClient, viewer_user: User, rom: Rom, platform: Platform
) -> None:
    hidden = make_rom(platform, "hidden")
    own = db_collection_handler.add_collection(
        Collection(name="Mine", description="", user_id=viewer_user.id),
        visibility=UNRESTRICTED,
    )
    db_collection_handler.add_roms_to_collection(
        own.id, [rom.id, hidden.id], visibility=UNRESTRICTED
    )
    hide(PermEntity.ROMS, hidden.id, user_id=viewer_user.id)

    body = client.put(
        f"/api/collections/{own.id}",
        headers=user_headers(viewer_user),
        data={"rom_ids": f"[{rom.id}]", "name": "Renamed"},
    ).json()

    assert body["rom_ids"] == [rom.id]
    assert _member_ids(own.id) == {rom.id, hidden.id}


def test_hidden_rom_cannot_be_put_into_a_collection(
    client: TestClient, viewer_user: User, platform: Platform
) -> None:
    hidden = make_rom(platform, "hidden")
    own = db_collection_handler.add_collection(
        Collection(name="Mine", description="", user_id=viewer_user.id),
        visibility=UNRESTRICTED,
    )
    hide(PermEntity.ROMS, hidden.id, user_id=viewer_user.id)

    client.put(
        f"/api/collections/{own.id}",
        headers=user_headers(viewer_user),
        data={"rom_ids": f"[{hidden.id}]"},
    )

    assert _member_ids(own.id) == set()


def test_hidden_platform_cascades_to_its_roms(
    client: TestClient, viewer_user: User, rom: Rom, platform: Platform
) -> None:
    hide(PermEntity.PLATFORMS, platform.id, user_id=viewer_user.id)
    listing = client.get("/api/roms", headers=user_headers(viewer_user)).json()
    assert rom.id not in listing["rom_id_index"]


def test_hidden_rom_cannot_be_downloaded_by_id(
    client: TestClient, viewer_user: User, rom: Rom
) -> None:
    hide(PermEntity.ROMS, rom.id, user_id=viewer_user.id)
    # Zip download of a hidden rom is masked as not-found.
    zip_resp = client.get(
        f"/api/roms/download?rom_ids={rom.id}", headers=user_headers(viewer_user)
    )
    assert zip_resp.status_code == status.HTTP_404_NOT_FOUND
    # Direct content stream is masked too (before any file lookup).
    content_resp = client.get(
        f"/api/roms/{rom.id}/content/whatever", headers=user_headers(viewer_user)
    )
    assert content_resp.status_code == status.HTTP_404_NOT_FOUND


def test_hidden_rom_update_is_404_masked(
    client: TestClient, editor_user: User, rom: Rom
) -> None:
    # Editor holds library-wide roms write (passes the coarse gate), so the
    # hidden rom must be 404-masked instead of being editable.
    hide(PermEntity.ROMS, rom.id, user_id=editor_user.id)
    resp = client.put(
        f"/api/roms/{rom.id}", headers=user_headers(editor_user), data={"name": "x"}
    )
    assert resp.status_code == status.HTTP_404_NOT_FOUND


def test_physical_game_create_on_hidden_platform_is_404_masked(
    client: TestClient,
    editor_user: User,
    platform: Platform,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Editor holds library-wide roms write, so the coarse gate passes. The
    # platform hide must mask the write before it reaches any side effect.
    hide(PermEntity.PLATFORMS, platform.id, user_id=editor_user.id)

    def _unreachable(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("scanned a rom onto a hidden platform")

    monkeypatch.setattr(rom_endpoints, "scan_rom", _unreachable)

    resp = client.post(
        "/api/roms/physical",
        headers=user_headers(editor_user),
        json={"platform_id": platform.id, "name": "Sonic"},
    )
    assert resp.status_code == status.HTTP_404_NOT_FOUND
    assert db_rom_handler.get_roms_scalar(platform_ids=[platform.id]) == []


def test_chunked_upload_to_hidden_platform_is_masked(
    client: TestClient, editor_user: User, platform: Platform
) -> None:
    # Editor has library-wide ROM write access, but hidden platforms must answer
    # exactly like missing ones to prevent enumeration.
    hide(PermEntity.PLATFORMS, platform.id, user_id=editor_user.id)

    headers = {
        **user_headers(editor_user),
        "x-upload-filename": "game.zip",
        "x-upload-total-size": "11",
        "x-upload-total-chunks": "2",
    }
    hidden = client.post(
        "/api/roms/upload/start",
        headers={**headers, "x-upload-platform": str(platform.id)},
    )
    missing = client.post(
        "/api/roms/upload/start",
        headers={**headers, "x-upload-platform": "999999"},
    )

    assert hidden.status_code == status.HTTP_400_BAD_REQUEST
    assert hidden.json() == missing.json()


@pytest.mark.parametrize(
    ("path", "exporter"),
    [
        ("/api/export/gamelist-xml", GamelistExporter),
        ("/api/export/pegasus", PegasusExporter),
    ],
)
def test_export_of_hidden_platform_is_404_masked(
    client: TestClient,
    editor_user: User,
    platform: Platform,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    exporter: type[GamelistExporter] | type[PegasusExporter],
) -> None:
    # Editor holds platforms write, so the coarse gate passes. The hide must
    # mask the export before it reads or rewrites the platform's metadata file.
    hide(PermEntity.PLATFORMS, platform.id, user_id=editor_user.id)

    async def _unreachable(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("exported a hidden platform")

    monkeypatch.setattr(exporter, "export_platform_to_file", _unreachable)

    resp = client.post(
        f"{path}?platform_ids={platform.id}", headers=user_headers(editor_user)
    )
    assert resp.status_code == status.HTTP_404_NOT_FOUND


def test_hidden_rom_props_update_is_404_masked(
    client: TestClient, viewer_user: User, rom: Rom
) -> None:
    # ROMS_USER_WRITE is a self-service scope every user holds, so the coarse
    # gate passes; the hidden rom must still be masked, not confirmed.
    hide(PermEntity.ROMS, rom.id, user_id=viewer_user.id)
    resp = client.put(
        f"/api/roms/{rom.id}/props",
        headers=user_headers(viewer_user),
        json={"rating": 5},
    )
    assert resp.status_code == status.HTTP_404_NOT_FOUND


def test_hidden_rom_patch_is_404_masked(
    client: TestClient, viewer_user: User, rom: Rom, rom_file: RomFile
) -> None:
    # patch_rom streams file bytes back; a hidden rom's bytes must not leak.
    hide(PermEntity.ROMS, rom.id, user_id=viewer_user.id)
    resp = client.post(
        f"/api/roms/{rom_file.id}/patch",
        headers=user_headers(viewer_user),
        data={"patch_file_id": rom_file.id},
    )
    assert resp.status_code == status.HTTP_404_NOT_FOUND


@pytest.mark.parametrize(
    ("path", "headers"),
    [
        ("/screenshots", {"x-upload-filename": "shot.png"}),
        ("/soundtracks", {"x-upload-filename": "track.mp3"}),
        ("/manuals", {"x-upload-filename": "manual.pdf"}),
        ("/manuals/files", {"x-upload-filename": "manual.pdf"}),
        ("/manuals/redownload", {}),
        ("/walkthroughs/files", {"x-upload-filename": "guide.txt"}),
    ],
)
def test_hidden_rom_child_upload_routes_are_404_masked(
    client: TestClient, editor_user: User, rom: Rom, path: str, headers: dict[str, str]
) -> None:
    # Editor holds library-wide roms write, so the coarse scope gate passes; the
    # child media routes must still mask the hidden rom instead of writing to it.
    hide(PermEntity.ROMS, rom.id, user_id=editor_user.id)
    resp = client.post(
        f"/api/roms/{rom.id}{path}", headers={**user_headers(editor_user), **headers}
    )
    assert resp.status_code == status.HTTP_404_NOT_FOUND


@pytest.mark.parametrize(
    ("path", "category"),
    [
        ("/screenshots/{file_id}", RomFileCategory.SCREENSHOT),
        ("/soundtracks/{file_id}", RomFileCategory.SOUNDTRACK),
        ("/manuals/files/{file_id}", RomFileCategory.MANUAL),
        ("/walkthroughs/files/{file_id}", RomFileCategory.WALKTHROUGH),
    ],
)
def test_hidden_rom_child_delete_routes_are_404_masked(
    client: TestClient,
    editor_user: User,
    rom: Rom,
    path: str,
    category: RomFileCategory,
) -> None:
    # The child file must match the route's category, otherwise the route 404s
    # on the category check and the visibility gate is never exercised.
    child = db_rom_handler.add_rom_file(
        RomFile(
            rom_id=rom.id,
            file_name=f"child.{category}",
            file_path=f"{rom.fs_path}/{category}",
            file_size_bytes=10,
            category=category,
        )
    )
    hide(PermEntity.ROMS, rom.id, user_id=editor_user.id)

    resp = client.delete(
        f"/api/roms/{rom.id}{path.format(file_id=child.id)}",
        headers=user_headers(editor_user),
    )
    assert resp.status_code == status.HTTP_404_NOT_FOUND
    # The row must survive: masking is worthless if the sink already ran.
    assert db_rom_handler.get_rom_file_by_id(child.id) is not None


def test_hidden_rom_gamefaqs_walkthrough_is_404_masked(
    client: TestClient, editor_user: User, rom: Rom, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The visibility gate must run before the outbound fetch, so a hidden rom
    # can't be used to make the server reach GameFAQs.
    def _unreachable(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("fetched a guide for a hidden rom")

    monkeypatch.setattr(walkthrough_endpoints, "fetch_gamefaqs_guide", _unreachable)
    hide(PermEntity.ROMS, rom.id, user_id=editor_user.id)

    resp = client.post(
        f"/api/roms/{rom.id}/walkthroughs/gamefaqs",
        headers=user_headers(editor_user),
        json={"url": "https://gamefaqs.gamespot.com/snes/1234-game/faqs/5678"},
    )
    assert resp.status_code == status.HTTP_404_NOT_FOUND


def test_hidden_rom_manual_delete_is_404_masked(
    client: TestClient, editor_user: User, rom: Rom, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Without a manual on disk the route 404s before the visibility gate, so
    # force the existence check to pass.
    monkeypatch.setattr(fs_resource_handler, "manual_exists", lambda _rom: True)
    hide(PermEntity.ROMS, rom.id, user_id=editor_user.id)

    resp = client.delete(
        f"/api/roms/{rom.id}/manuals", headers=user_headers(editor_user)
    )
    assert resp.status_code == status.HTTP_404_NOT_FOUND


@pytest.mark.parametrize(
    "path", ["/soundtracks/metadata", "/notes", "/notes/identifiers"]
)
def test_hidden_rom_child_read_routes_are_404_masked(
    client: TestClient, viewer_user: User, rom: Rom, path: str
) -> None:
    hide(PermEntity.ROMS, rom.id, user_id=viewer_user.id)
    resp = client.get(f"/api/roms/{rom.id}{path}", headers=user_headers(viewer_user))
    assert resp.status_code == status.HTTP_404_NOT_FOUND


def test_hidden_rom_note_write_routes_are_404_masked(
    client: TestClient, viewer_user: User, rom: Rom
) -> None:
    # ROMS_USER_WRITE is self-service, so only the entity check can mask these.
    hide(PermEntity.ROMS, rom.id, user_id=viewer_user.id)
    headers = user_headers(viewer_user)

    create = client.post(
        f"/api/roms/{rom.id}/notes", headers=headers, json={"title": "x"}
    )
    assert create.status_code == status.HTTP_404_NOT_FOUND

    update = client.put(
        f"/api/roms/{rom.id}/notes/1", headers=headers, json={"title": "x"}
    )
    assert update.status_code == status.HTTP_404_NOT_FOUND

    delete = client.delete(f"/api/roms/{rom.id}/notes/1", headers=headers)
    assert delete.status_code == status.HTTP_404_NOT_FOUND


def test_note_on_hidden_rom_not_reachable_via_visible_rom_path(
    client: TestClient, viewer_user: User, rom: Rom, platform: Platform
) -> None:
    # The path rom only authorizes itself: a note belonging to a hidden rom must
    # not be reachable by pairing its id with a visible rom in the path.
    hidden = make_rom(platform, "hidden_rom")
    note = db_rom_handler.create_rom_note(
        rom_id=hidden.id, user_id=viewer_user.id, title="secret"
    )
    hide(PermEntity.ROMS, hidden.id, user_id=viewer_user.id)
    headers = user_headers(viewer_user)

    update = client.put(
        f"/api/roms/{rom.id}/notes/{note['id']}", headers=headers, json={"title": "x"}
    )
    assert update.status_code == status.HTTP_404_NOT_FOUND

    delete = client.delete(f"/api/roms/{rom.id}/notes/{note['id']}", headers=headers)
    assert delete.status_code == status.HTTP_404_NOT_FOUND

    surviving = db_rom_handler.get_rom_notes(rom_id=hidden.id, user_id=viewer_user.id)
    assert [n.title for n in surviving] == ["secret"]


def test_visible_rom_child_route_is_not_masked(
    client: TestClient, viewer_user: User, rom: Rom
) -> None:
    # Control: the same route reaches its handler when the rom isn't hidden.
    resp = client.get(f"/api/roms/{rom.id}/notes", headers=user_headers(viewer_user))
    assert resp.status_code == status.HTTP_200_OK


def test_delete_requires_delete_grant_even_with_write_scope(
    client: TestClient, viewer_user: User, platform: Platform
) -> None:
    # Group can read+write platforms but NOT delete them.
    gid = _make_group(
        "platform-writers",
        [
            (PermEntity.PLATFORMS, PermAction.READ, False),
            (PermEntity.PLATFORMS, PermAction.WRITE, False),
        ],
    )
    db_user_handler.update_user(viewer_user.id, {"permission_group_id": gid})
    user = db_user_handler.get_user(viewer_user.id)
    assert user is not None

    # Coarse PLATFORMS_WRITE is present (projected from the write grant), so the
    # request passes the scope gate and is rejected by the fine delete check.
    assert "platforms.write" in {s.value for s in user.oauth_scopes}
    resp = client.delete(f"/api/platforms/{platform.id}", headers=user_headers(user))
    assert resp.status_code == status.HTTP_403_FORBIDDEN


def test_admin_can_delete_platform(
    client: TestClient, admin_user: User, platform: Platform
) -> None:
    resp = client.delete(
        f"/api/platforms/{platform.id}", headers=user_headers(admin_user)
    )
    assert resp.status_code == status.HTTP_200_OK


def test_rom_filters_leave_out_hidden_platforms(
    client: TestClient, viewer_user: User, platform: Platform, rom: Rom
) -> None:
    hidden_platform = make_platform("snes")
    make_rom(hidden_platform, "on a hidden platform")
    hide(PermEntity.PLATFORMS, hidden_platform.id, user_id=viewer_user.id)

    response = client.get("/api/roms/filters", headers=user_headers(viewer_user))

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["platforms"] == [platform.id]


def test_own_save_on_a_hidden_rom_is_404(
    client: TestClient, viewer_user: User, rom: Rom
) -> None:
    save = make_save(rom, viewer_user, "hidden.sav")
    hide(PermEntity.ROMS, rom.id, user_id=viewer_user.id)

    response = client.get(f"/api/saves/{save.id}", headers=user_headers(viewer_user))

    assert response.status_code == status.HTTP_404_NOT_FOUND


def test_own_state_on_a_hidden_rom_is_404(
    client: TestClient, viewer_user: User, rom: Rom
) -> None:
    state = make_state(rom, viewer_user, "hidden.state")
    hide(PermEntity.ROMS, rom.id, user_id=viewer_user.id)

    response = client.get(f"/api/states/{state.id}", headers=user_headers(viewer_user))

    assert response.status_code == status.HTTP_404_NOT_FOUND


def test_play_sessions_on_hidden_roms_are_left_out(
    client: TestClient, viewer_user: User, platform: Platform, rom: Rom
) -> None:
    hidden = make_rom(platform, "hidden")
    start = datetime.now(timezone.utc) - timedelta(hours=2)
    db_play_session_handler.add_sessions(
        [
            PlaySession(
                user_id=viewer_user.id,
                rom_id=rom_id,
                start_time=start,
                end_time=start + timedelta(minutes=30),
                duration_ms=30 * 60 * 1000,
            )
            for rom_id in (rom.id, hidden.id)
        ]
    )
    hide(PermEntity.ROMS, hidden.id, user_id=viewer_user.id)

    response = client.get("/api/play-sessions", headers=user_headers(viewer_user))

    assert response.status_code == status.HTTP_200_OK
    assert [s["rom_id"] for s in response.json()] == [rom.id]


@pytest.mark.parametrize("by", ["rom_id", "device_id"])
def test_filtered_play_sessions_skip_hidden_roms(
    client: TestClient, viewer_user: User, platform: Platform, rom: Rom, by: str
) -> None:
    hidden = make_rom(platform, "hidden")
    device = db_device_handler.add_device(
        Device(id="handheld", user_id=viewer_user.id, name="Handheld")
    )
    start = datetime.now(timezone.utc) - timedelta(hours=2)
    db_play_session_handler.add_sessions(
        [
            PlaySession(
                user_id=viewer_user.id,
                rom_id=rom_id,
                device_id=device.id,
                start_time=start,
                end_time=start + timedelta(minutes=30),
                duration_ms=30 * 60 * 1000,
            )
            for rom_id in (rom.id, hidden.id)
        ]
    )
    hide(PermEntity.ROMS, hidden.id, user_id=viewer_user.id)
    params = {"rom_id": rom.id} if by == "rom_id" else {"device_id": device.id}

    response = client.get(
        "/api/play-sessions", params=params, headers=user_headers(viewer_user)
    )

    assert response.status_code == status.HTTP_200_OK
    assert [s["rom_id"] for s in response.json()] == [rom.id]


def test_hidden_play_sessions_do_not_shorten_a_page(
    client: TestClient, viewer_user: User, platform: Platform, rom: Rom
) -> None:
    hidden = make_rom(platform, "hidden")
    now = datetime.now(timezone.utc)
    # The newest session is on the hidden ROM, so a slice taken first comes back empty.
    db_play_session_handler.add_sessions(
        [
            PlaySession(
                user_id=viewer_user.id,
                rom_id=rom_id,
                start_time=now - timedelta(hours=hours_ago),
                end_time=now - timedelta(hours=hours_ago) + timedelta(minutes=30),
                duration_ms=30 * 60 * 1000,
            )
            for rom_id, hours_ago in ((hidden.id, 1), (rom.id, 2))
        ]
    )
    hide(PermEntity.ROMS, hidden.id, user_id=viewer_user.id)

    response = client.get(
        "/api/play-sessions", params={"limit": 1}, headers=user_headers(viewer_user)
    )

    assert response.status_code == status.HTTP_200_OK
    assert [s["rom_id"] for s in response.json()] == [rom.id]


def test_hidden_member_survives_a_removal(
    client: TestClient, viewer_user: User, rom: Rom, platform: Platform
) -> None:
    hidden = make_rom(platform, "hidden")
    own = db_collection_handler.add_collection(
        Collection(name="Mine", description="", user_id=viewer_user.id),
        visibility=UNRESTRICTED,
    )
    db_collection_handler.add_roms_to_collection(
        own.id, [rom.id, hidden.id], visibility=UNRESTRICTED
    )
    hide(PermEntity.ROMS, hidden.id, user_id=viewer_user.id)

    response = client.request(
        "DELETE",
        f"/api/collections/{own.id}/roms",
        headers=user_headers(viewer_user),
        json={"rom_ids": [rom.id, hidden.id]},
    )

    assert response.status_code == status.HTTP_200_OK
    assert _member_ids(own.id) == {hidden.id}
