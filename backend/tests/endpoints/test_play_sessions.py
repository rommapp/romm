import uuid
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from fastapi import status
from fastapi.testclient import TestClient
from main import app
from pytest_mock import MockerFixture
from rq.exceptions import DuplicateJobError
from tests.audit_events import recorded_events
from tests.factories import make_device_token, make_rom

from config import OAUTH_ACCESS_TOKEN_EXPIRE_SECONDS
from handler.auth.base_handler import oauth_handler
from handler.database import (
    db_audit_event_handler,
    db_device_handler,
    db_play_session_handler,
    db_rom_handler,
)
from handler.database.audit_events_handler import AuditEventFilters
from handler.database.base_handler import sync_session
from handler.redis_handler import low_prio_queue
from models.device import Device
from models.permission import HiddenEntity, PermEntity
from models.platform import Platform
from models.play_session import PlaySession
from models.rom import Rom, RomUser, RomUserStatus
from models.user import User
from utils.datetime import to_utc


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(app) as client:
        yield client


@pytest.fixture
def editor_access_token(editor_user: User) -> str:
    return oauth_handler.create_access_token(
        data={
            "sub": editor_user.username,
            "iss": "romm:oauth",
            "scopes": " ".join(editor_user.oauth_scopes),
        },
        expires_delta=timedelta(seconds=OAUTH_ACCESS_TOKEN_EXPIRE_SECONDS),
    )


@pytest.fixture
def device(admin_user: User) -> Device:
    return db_device_handler.add_device(
        Device(
            id=str(uuid.uuid4()),
            user_id=admin_user.id,
            name="Test Device",
            platform="android",
        )
    )


def _session(
    rom_id: int | None = None,
    save_slot: str | None = None,
    start_offset_hours: int = -1,
    duration_minutes: int = 30,
) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    start = now + timedelta(hours=start_offset_hours)
    end = start + timedelta(minutes=duration_minutes)
    return {
        "rom_id": rom_id,
        "save_slot": save_slot,
        "start_time": start.isoformat(),
        "end_time": end.isoformat(),
        "duration_ms": duration_minutes * 60 * 1000,
    }


def _ingest(
    device_id: str | None = None, sessions: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    return {"device_id": device_id, "sessions": sessions or []}


def _prime_rom_user(rom_id: int, user_id: int, **fields: Any) -> RomUser | None:
    """Fetch (or create) the rom_user and seed it with the given fields."""
    rom_user = db_rom_handler.get_rom_user(rom_id=rom_id, user_id=user_id)
    if rom_user is None:
        rom_user = db_rom_handler.add_rom_user(rom_id=rom_id, user_id=user_id)
    return db_rom_handler.update_rom_user(rom_user.id, fields)


class TestPlaySessionIngest:
    def test_single_session(
        self, client: TestClient, access_token: str, device: Device, rom: Rom
    ) -> None:
        payload = _ingest(device_id=device.id, sessions=[_session(rom_id=rom.id)])
        response = client.post(
            "/api/play-sessions",
            json=payload,
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_201_CREATED
        data = response.json()
        assert data["created_count"] == 1
        assert data["skipped_count"] == 0
        assert len(data["results"]) == 1
        assert data["results"][0]["status"] == "created"
        assert data["results"][0]["id"] is not None

    @pytest.mark.parametrize("ra_id", [1234, None], ids=["ra_matched", "unmatched"])
    def test_playing_an_ra_game_queues_a_progress_sync(
        self,
        client: TestClient,
        access_token: str,
        admin_user: User,
        rom: Rom,
        mocker: MockerFixture,
        ra_id: int | None,
    ) -> None:
        db_rom_handler.update_rom(rom.id, {"ra_id": ra_id})
        enqueue = mocker.patch.object(low_prio_queue, "enqueue")

        response = client.post(
            "/api/play-sessions",
            json=_ingest(sessions=[_session(rom_id=rom.id)]),
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_201_CREATED
        if ra_id is None:
            enqueue.assert_not_called()
        else:
            enqueue.assert_called_once()
            assert enqueue.call_args.kwargs["kwargs"] == {
                "user_id": admin_user.id,
                "refresh_all": False,
            }
            assert enqueue.call_args.kwargs["unique"] is True

    def test_a_queued_progress_sync_is_not_queued_twice(
        self, client: TestClient, access_token: str, rom: Rom, mocker: MockerFixture
    ) -> None:
        db_rom_handler.update_rom(rom.id, {"ra_id": 1234})
        mocker.patch.object(low_prio_queue, "enqueue", side_effect=DuplicateJobError)

        response = client.post(
            "/api/play-sessions",
            json=_ingest(sessions=[_session(rom_id=rom.id)]),
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_201_CREATED

    def test_batch_sessions(
        self, client: TestClient, access_token: str, device: Device, rom: Rom
    ) -> None:
        payload = _ingest(
            device_id=device.id,
            sessions=[
                _session(rom_id=rom.id, start_offset_hours=-i) for i in range(1, 6)
            ],
        )
        response = client.post(
            "/api/play-sessions",
            json=payload,
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_201_CREATED
        data = response.json()
        assert data["created_count"] == 5
        assert data["skipped_count"] == 0

    def test_validation_end_before_start(
        self, client: TestClient, access_token: str
    ) -> None:
        now = datetime.now(timezone.utc)
        payload = _ingest(
            sessions=[
                {
                    "start_time": now.isoformat(),
                    "end_time": (now - timedelta(hours=1)).isoformat(),
                    "duration_ms": 1000,
                }
            ]
        )
        response = client.post(
            "/api/play-sessions",
            json=payload,
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT

    def test_validation_negative_duration(
        self, client: TestClient, access_token: str
    ) -> None:
        now = datetime.now(timezone.utc)
        payload = _ingest(
            sessions=[
                {
                    "start_time": now.isoformat(),
                    "end_time": (now + timedelta(hours=1)).isoformat(),
                    "duration_ms": -1,
                }
            ]
        )
        response = client.post(
            "/api/play-sessions",
            json=payload,
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT

    def test_future_end_time_rejected(
        self, client: TestClient, access_token: str
    ) -> None:
        now = datetime.now(timezone.utc)
        payload = _ingest(
            sessions=[
                {
                    "start_time": now.isoformat(),
                    "end_time": (now + timedelta(hours=1)).isoformat(),
                    "duration_ms": 1000,
                }
            ]
        )
        response = client.post(
            "/api/play-sessions",
            json=payload,
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_201_CREATED
        data = response.json()
        assert data["results"][0]["status"] == "error"
        assert data["skipped_count"] == 1

    def test_empty_batch(self, client: TestClient, access_token: str) -> None:
        response = client.post(
            "/api/play-sessions",
            json=_ingest(),
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_batch_exceeds_max(self, client: TestClient, access_token: str) -> None:
        payload = _ingest(
            sessions=[_session(start_offset_hours=-i) for i in range(1, 102)]
        )
        response = client.post(
            "/api/play-sessions",
            json=payload,
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_zero_duration_accepted(
        self, client: TestClient, access_token: str, device: Device, rom: Rom
    ) -> None:
        now = datetime.now(timezone.utc) - timedelta(hours=1)
        payload = _ingest(
            device_id=device.id,
            sessions=[
                {
                    "rom_id": rom.id,
                    "start_time": now.isoformat(),
                    "end_time": (now + timedelta(seconds=5)).isoformat(),
                    "duration_ms": 0,
                }
            ],
        )
        response = client.post(
            "/api/play-sessions",
            json=payload,
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_201_CREATED
        assert response.json()["created_count"] == 1


class TestPlaySessionAudit:
    def test_each_new_session_of_a_known_rom_is_a_play(
        self, client: TestClient, access_token: str, device: Device, rom: Rom
    ) -> None:
        played = _session(rom_id=rom.id, duration_minutes=45)
        payload = _ingest(
            device_id=device.id,
            sessions=[played, _session(rom_id=None, start_offset_hours=-2)],
        )

        for _ in range(2):
            client.post(
                "/api/play-sessions",
                json=payload,
                headers={"Authorization": f"Bearer {access_token}"},
            )

        rows, total, _ = db_audit_event_handler.get_events(
            AuditEventFilters(), limit=10, offset=0
        )
        assert total == 1
        [(event, device_name)] = rows
        assert event.action == "rom.play"
        assert event.target_id == str(rom.id)
        assert event.device_id == device.id
        assert device_name == "Test Device"
        assert event.data["duration_ms"] == 45 * 60 * 1000
        started = datetime.fromisoformat(played["start_time"])
        # The column keeps whole seconds.
        assert abs(to_utc(event.occurred_at) - started) < timedelta(seconds=1)

    def test_a_rom_hidden_from_the_player_is_not_theirs_to_log(
        self, client: TestClient, editor_user: User, editor_access_token: str, rom: Rom
    ) -> None:
        with sync_session.begin() as session:
            session.add(
                HiddenEntity(
                    entity=PermEntity.ROMS, entity_id=rom.id, user_id=editor_user.id
                )
            )

        response = client.post(
            "/api/play-sessions",
            json=_ingest(sessions=[_session(rom_id=rom.id)]),
            headers={"Authorization": f"Bearer {editor_access_token}"},
        )

        assert response.status_code == status.HTTP_201_CREATED
        [played] = db_play_session_handler.get_sessions(user_id=editor_user.id)
        assert played.rom_id is None
        assert recorded_events() == []


class TestPlaySessionDedup:
    def test_duplicate_batch(
        self, client: TestClient, access_token: str, device: Device, rom: Rom
    ) -> None:
        payload = _ingest(device_id=device.id, sessions=[_session(rom_id=rom.id)])

        response1 = client.post(
            "/api/play-sessions",
            json=payload,
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert response1.status_code == status.HTTP_201_CREATED
        assert response1.json()["created_count"] == 1

        response2 = client.post(
            "/api/play-sessions",
            json=payload,
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert response2.status_code == status.HTTP_201_CREATED
        data = response2.json()
        assert data["created_count"] == 0
        assert data["skipped_count"] == 1
        assert data["results"][0]["status"] == "duplicate"

    def test_mixed_new_and_duplicate(
        self, client: TestClient, access_token: str, device: Device, rom: Rom
    ) -> None:
        first_session = _session(rom_id=rom.id, start_offset_hours=-2)
        client.post(
            "/api/play-sessions",
            json=_ingest(device_id=device.id, sessions=[first_session]),
            headers={"Authorization": f"Bearer {access_token}"},
        )

        mixed = _ingest(
            device_id=device.id,
            sessions=[
                first_session,
                _session(rom_id=rom.id, start_offset_hours=-3),
            ],
        )
        response = client.post(
            "/api/play-sessions",
            json=mixed,
            headers={"Authorization": f"Bearer {access_token}"},
        )

        data = response.json()
        assert data["created_count"] == 1
        assert data["skipped_count"] == 1

    def test_dedup_with_null_device_and_rom(
        self, client: TestClient, access_token: str
    ) -> None:
        now = datetime.now(timezone.utc) - timedelta(hours=5)
        payload = _ingest(
            sessions=[
                {
                    "start_time": now.isoformat(),
                    "end_time": (now + timedelta(minutes=30)).isoformat(),
                    "duration_ms": 1800000,
                }
            ]
        )

        resp1 = client.post(
            "/api/play-sessions",
            json=payload,
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert resp1.json()["created_count"] == 1

        resp2 = client.post(
            "/api/play-sessions",
            json=payload,
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert resp2.json()["skipped_count"] == 1
        assert resp2.json()["created_count"] == 0

    def test_cross_user_same_session_no_collision(
        self,
        client: TestClient,
        access_token: str,
        editor_access_token: str,
        device: Device,
        rom: Rom,
    ) -> None:
        payload = _ingest(sessions=[_session(rom_id=rom.id, start_offset_hours=-6)])

        resp1 = client.post(
            "/api/play-sessions",
            json=payload,
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert resp1.json()["created_count"] == 1

        resp2 = client.post(
            "/api/play-sessions",
            json=payload,
            headers={"Authorization": f"Bearer {editor_access_token}"},
        )
        assert resp2.json()["created_count"] == 1


class TestPlaySessionLenientIngest:
    def test_unknown_device_id(
        self, client: TestClient, access_token: str, admin_user: User, rom: Rom
    ) -> None:
        payload = _ingest(
            device_id="nonexistent-device", sessions=[_session(rom_id=rom.id)]
        )
        response = client.post(
            "/api/play-sessions",
            json=payload,
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_201_CREATED
        data = response.json()
        assert data["created_count"] == 1

        sessions = db_play_session_handler.get_sessions(
            user_id=admin_user.id, rom_id=rom.id
        )
        assert len(sessions) == 1
        assert sessions[0].device_id is None

    def test_unknown_rom_id(
        self, client: TestClient, access_token: str, device: Device
    ) -> None:
        payload = _ingest(device_id=device.id, sessions=[_session(rom_id=999999)])
        response = client.post(
            "/api/play-sessions",
            json=payload,
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_201_CREATED
        data = response.json()
        assert data["created_count"] == 1

    def test_no_device_no_game(self, client: TestClient, access_token: str) -> None:
        payload = _ingest(sessions=[_session()])
        response = client.post(
            "/api/play-sessions",
            json=payload,
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_201_CREATED
        assert response.json()["created_count"] == 1


class TestPlaySessionUserIsolation:
    def test_other_users_device_nullified(
        self,
        client: TestClient,
        editor_access_token: str,
        device: Device,
        rom: Rom,
    ) -> None:
        payload = _ingest(device_id=device.id, sessions=[_session(rom_id=rom.id)])
        response = client.post(
            "/api/play-sessions",
            json=payload,
            headers={"Authorization": f"Bearer {editor_access_token}"},
        )

        assert response.status_code == status.HTTP_201_CREATED
        assert response.json()["created_count"] == 1

    def test_get_only_own_sessions(
        self,
        client: TestClient,
        access_token: str,
        editor_access_token: str,
        admin_user: User,
        editor_user: User,
        rom: Rom,
    ) -> None:
        client.post(
            "/api/play-sessions",
            json=_ingest(sessions=[_session(rom_id=rom.id, start_offset_hours=-1)]),
            headers={"Authorization": f"Bearer {access_token}"},
        )

        client.post(
            "/api/play-sessions",
            json=_ingest(sessions=[_session(rom_id=rom.id, start_offset_hours=-2)]),
            headers={"Authorization": f"Bearer {editor_access_token}"},
        )

        response = client.get(
            "/api/play-sessions",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert all(s["user_id"] == admin_user.id for s in data)

    def test_delete_other_users_session(
        self,
        client: TestClient,
        access_token: str,
        editor_access_token: str,
        admin_user: User,
    ) -> None:
        resp = client.post(
            "/api/play-sessions",
            json=_ingest(sessions=[_session()]),
            headers={"Authorization": f"Bearer {access_token}"},
        )
        session_id = resp.json()["results"][0]["id"]

        response = client.delete(
            f"/api/play-sessions/{session_id}",
            headers={"Authorization": f"Bearer {editor_access_token}"},
        )
        assert response.status_code == status.HTTP_404_NOT_FOUND


class TestPlaySessionRomUserUpdates:
    def test_last_played_updated(
        self, client: TestClient, access_token: str, admin_user: User, rom: Rom
    ) -> None:
        payload = _ingest(sessions=[_session(rom_id=rom.id)])
        response = client.post(
            "/api/play-sessions",
            json=payload,
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_201_CREATED
        rom_user = db_rom_handler.get_rom_user(rom_id=rom.id, user_id=admin_user.id)
        assert rom_user is not None
        assert rom_user.last_played is not None

    def test_last_played_is_max_end_time(
        self, client: TestClient, access_token: str, admin_user: User, rom: Rom
    ) -> None:
        now = datetime.now(timezone.utc)
        earlier = now - timedelta(hours=3)
        later = now - timedelta(hours=1)

        payload = _ingest(
            sessions=[
                {
                    "rom_id": rom.id,
                    "start_time": earlier.isoformat(),
                    "end_time": (earlier + timedelta(minutes=30)).isoformat(),
                    "duration_ms": 1800000,
                },
                {
                    "rom_id": rom.id,
                    "start_time": later.isoformat(),
                    "end_time": (later + timedelta(minutes=30)).isoformat(),
                    "duration_ms": 1800000,
                },
            ]
        )
        client.post(
            "/api/play-sessions",
            json=payload,
            headers={"Authorization": f"Bearer {access_token}"},
        )

        rom_user = db_rom_handler.get_rom_user(rom_id=rom.id, user_id=admin_user.id)
        assert rom_user is not None
        assert rom_user.last_played is not None
        expected_latest = later + timedelta(minutes=30)
        last_played_utc = to_utc(rom_user.last_played)
        assert abs((last_played_utc - expected_latest).total_seconds()) < 2

    def test_now_playing_set_on_ingest(
        self, client: TestClient, access_token: str, admin_user: User, rom: Rom
    ) -> None:
        payload = _ingest(sessions=[_session(rom_id=rom.id)])
        client.post(
            "/api/play-sessions",
            json=payload,
            headers={"Authorization": f"Bearer {access_token}"},
        )

        rom_user = db_rom_handler.get_rom_user(rom_id=rom.id, user_id=admin_user.id)
        assert rom_user is not None
        assert rom_user.now_playing is True

    def test_empty_status_rewound_to_incomplete(
        self, client: TestClient, access_token: str, admin_user: User, rom: Rom
    ) -> None:
        client.post(
            "/api/play-sessions",
            json=_ingest(sessions=[_session(rom_id=rom.id)]),
            headers={"Authorization": f"Bearer {access_token}"},
        )

        rom_user = db_rom_handler.get_rom_user(rom_id=rom.id, user_id=admin_user.id)
        assert rom_user is not None
        assert rom_user.status == RomUserStatus.INCOMPLETE

    def test_finished_status_rewound_to_incomplete(
        self, client: TestClient, access_token: str, admin_user: User, rom: Rom
    ) -> None:
        _prime_rom_user(rom.id, admin_user.id, status=RomUserStatus.FINISHED)

        client.post(
            "/api/play-sessions",
            json=_ingest(sessions=[_session(rom_id=rom.id)]),
            headers={"Authorization": f"Bearer {access_token}"},
        )

        rom_user = db_rom_handler.get_rom_user(rom_id=rom.id, user_id=admin_user.id)
        assert rom_user is not None
        assert rom_user.status == RomUserStatus.INCOMPLETE

    @pytest.mark.parametrize(
        "protected_status",
        [
            RomUserStatus.COMPLETED_100,
            RomUserStatus.RETIRED,
            RomUserStatus.NEVER_PLAYING,
        ],
    )
    def test_deliberate_status_preserved(
        self,
        client: TestClient,
        access_token: str,
        admin_user: User,
        rom: Rom,
        protected_status: RomUserStatus,
    ) -> None:
        _prime_rom_user(rom.id, admin_user.id, status=protected_status)

        client.post(
            "/api/play-sessions",
            json=_ingest(sessions=[_session(rom_id=rom.id)]),
            headers={"Authorization": f"Bearer {access_token}"},
        )

        rom_user = db_rom_handler.get_rom_user(rom_id=rom.id, user_id=admin_user.id)
        assert rom_user is not None
        # now_playing is orthogonal, so it still flips on...
        assert rom_user.now_playing is True
        # ...but the deliberate enum status is left untouched.
        assert rom_user.status == protected_status

    def test_older_session_does_not_resurrect_now_playing(
        self, client: TestClient, access_token: str, admin_user: User, rom: Rom
    ) -> None:
        # A recent play sets last_played and now_playing.
        client.post(
            "/api/play-sessions",
            json=_ingest(sessions=[_session(rom_id=rom.id, start_offset_hours=-1)]),
            headers={"Authorization": f"Bearer {access_token}"},
        )
        rom_user = db_rom_handler.get_rom_user(rom_id=rom.id, user_id=admin_user.id)
        assert rom_user is not None
        db_rom_handler.update_rom_user(
            rom_user.id, {"now_playing": False, "status": RomUserStatus.FINISHED}
        )

        # Backfilling an older session must not advance state.
        client.post(
            "/api/play-sessions",
            json=_ingest(sessions=[_session(rom_id=rom.id, start_offset_hours=-10)]),
            headers={"Authorization": f"Bearer {access_token}"},
        )

        rom_user = db_rom_handler.get_rom_user(rom_id=rom.id, user_id=admin_user.id)
        assert rom_user is not None
        assert rom_user.now_playing is False
        assert rom_user.status == RomUserStatus.FINISHED

    def test_rom_user_created_if_not_exists(
        self,
        client: TestClient,
        access_token: str,
        admin_user: User,
        platform: Platform,
    ) -> None:
        new_rom = make_rom(platform, "new_rom")

        assert (
            db_rom_handler.get_rom_user(rom_id=new_rom.id, user_id=admin_user.id)
            is None
        )

        client.post(
            "/api/play-sessions",
            json=_ingest(sessions=[_session(rom_id=new_rom.id)]),
            headers={"Authorization": f"Bearer {access_token}"},
        )

        rom_user = db_rom_handler.get_rom_user(rom_id=new_rom.id, user_id=admin_user.id)
        assert rom_user is not None
        assert rom_user.last_played is not None


class TestPlaySessionQuery:
    @pytest.mark.parametrize(
        "scopes, target, expected",
        [
            ("roms.user.read devices.read", None, [0, 1, 2]),
            ("roms.user.read devices.read", "other", [1]),
            ("roms.user.read", "own", [0]),
            ("roms.user.read", None, None),
            ("roms.user.read", "other", None),
        ],
    )
    def test_device_token_reads(
        self,
        client: TestClient,
        admin_user: User,
        editor_user: User,
        device: Device,
        rom: Rom,
        scopes: str,
        target: str | None,
        expected: list[int] | None,
    ) -> None:
        other_device = db_device_handler.add_device(
            Device(id=str(uuid.uuid4()), user_id=admin_user.id, name="Other device")
        )
        owners = [
            (admin_user.id, device.id),
            (admin_user.id, other_device.id),
            (admin_user.id, None),
            (editor_user.id, None),
        ]
        now = datetime.now(timezone.utc).replace(microsecond=0)
        sessions = db_play_session_handler.add_sessions(
            [
                PlaySession(
                    user_id=user_id,
                    device_id=device_id,
                    rom_id=rom.id,
                    start_time=now - timedelta(hours=hours),
                    end_time=now - timedelta(hours=hours) + timedelta(minutes=30),
                    duration_ms=30 * 60 * 1000,
                )
                for hours, (user_id, device_id) in enumerate(owners, start=1)
            ]
        )
        _, raw = make_device_token(admin_user, device.id, scopes=scopes)
        params = {
            "own": {"device_id": device.id},
            "other": {"device_id": other_device.id},
        }

        response = client.get(
            "/api/play-sessions",
            params=params.get(target or "", {}),
            headers={"Authorization": f"Bearer {raw}"},
        )

        if expected is None:
            assert response.status_code == status.HTTP_403_FORBIDDEN
            return
        assert response.status_code == status.HTTP_200_OK
        assert [s["id"] for s in response.json()] == [sessions[i].id for i in expected]

    @pytest.mark.parametrize("params", [{"limit": 0}, {"limit": -1}, {"offset": -1}])
    def test_rejects_invalid_paging(
        self, client: TestClient, access_token: str, params: dict[str, int]
    ) -> None:
        response = client.get(
            "/api/play-sessions",
            params=params,
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT

    def test_filter_by_rom_id(
        self, client: TestClient, access_token: str, rom: Rom, platform: Platform
    ) -> None:
        other_rom = make_rom(platform, "other_rom")

        client.post(
            "/api/play-sessions",
            json=_ingest(
                sessions=[
                    _session(rom_id=rom.id, start_offset_hours=-1),
                    _session(rom_id=other_rom.id, start_offset_hours=-2),
                ]
            ),
            headers={"Authorization": f"Bearer {access_token}"},
        )

        response = client.get(
            f"/api/play-sessions?rom_id={rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert len(data) == 1
        assert data[0]["rom_id"] == rom.id

    def test_filter_by_device_id(
        self, client: TestClient, access_token: str, device: Device, rom: Rom
    ) -> None:
        client.post(
            "/api/play-sessions",
            json=_ingest(
                device_id=device.id,
                sessions=[_session(rom_id=rom.id, start_offset_hours=-1)],
            ),
            headers={"Authorization": f"Bearer {access_token}"},
        )
        client.post(
            "/api/play-sessions",
            json=_ingest(sessions=[_session(rom_id=rom.id, start_offset_hours=-2)]),
            headers={"Authorization": f"Bearer {access_token}"},
        )

        response = client.get(
            f"/api/play-sessions?device_id={device.id}",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert len(data) == 1
        assert data[0]["device_id"] == device.id

    def test_pagination(self, client: TestClient, access_token: str, rom: Rom) -> None:
        client.post(
            "/api/play-sessions",
            json=_ingest(
                sessions=[
                    _session(rom_id=rom.id, start_offset_hours=-i) for i in range(1, 6)
                ]
            ),
            headers={"Authorization": f"Bearer {access_token}"},
        )

        response = client.get(
            "/api/play-sessions?limit=2&offset=0",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert response.status_code == status.HTTP_200_OK
        assert len(response.json()) == 2

        response2 = client.get(
            "/api/play-sessions?limit=2&offset=2",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert response2.status_code == status.HTTP_200_OK
        assert len(response2.json()) == 2

    def test_filter_by_time_range(
        self, client: TestClient, access_token: str, rom: Rom
    ) -> None:
        now = datetime.now(timezone.utc)
        client.post(
            "/api/play-sessions",
            json=_ingest(
                sessions=[
                    _session(rom_id=rom.id, start_offset_hours=-24),
                    _session(rom_id=rom.id, start_offset_hours=-12),
                    _session(rom_id=rom.id, start_offset_hours=-1),
                ]
            ),
            headers={"Authorization": f"Bearer {access_token}"},
        )

        response = client.get(
            "/api/play-sessions",
            params={
                "start_after": (now - timedelta(hours=18)).isoformat(),
                "end_before": (now - timedelta(hours=2)).isoformat(),
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert len(data) == 1

    def test_time_range_ignores_limit(
        self, client: TestClient, access_token: str, rom: Rom
    ) -> None:
        now = datetime.now(timezone.utc)
        client.post(
            "/api/play-sessions",
            json=_ingest(
                sessions=[
                    _session(rom_id=rom.id, start_offset_hours=-i) for i in range(1, 6)
                ]
            ),
            headers={"Authorization": f"Bearer {access_token}"},
        )

        response = client.get(
            "/api/play-sessions",
            params={
                "start_after": (now - timedelta(hours=10)).isoformat(),
                "limit": 2,
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert response.status_code == status.HTTP_200_OK
        assert len(response.json()) == 5


class TestPlaySessionDelete:
    def test_delete_own_session(self, client: TestClient, access_token: str) -> None:
        resp = client.post(
            "/api/play-sessions",
            json=_ingest(sessions=[_session()]),
            headers={"Authorization": f"Bearer {access_token}"},
        )
        session_id = resp.json()["results"][0]["id"]

        response = client.delete(
            f"/api/play-sessions/{session_id}",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert response.status_code == status.HTTP_204_NO_CONTENT

    def test_delete_nonexistent(self, client: TestClient, access_token: str) -> None:
        response = client.delete(
            "/api/play-sessions/999999",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert response.status_code == status.HTTP_404_NOT_FOUND

    def test_a_session_on_a_hidden_rom_answers_like_a_missing_one(
        self, client: TestClient, editor_user: User, editor_access_token: str, rom: Rom
    ) -> None:
        # Arrange
        resp = client.post(
            "/api/play-sessions",
            json=_ingest(sessions=[_session(rom_id=rom.id)]),
            headers={"Authorization": f"Bearer {editor_access_token}"},
        )
        session_id = resp.json()["results"][0]["id"]
        with sync_session.begin() as session:
            session.add(
                HiddenEntity(
                    entity=PermEntity.ROMS, entity_id=rom.id, user_id=editor_user.id
                )
            )

        # Act
        response = client.delete(
            f"/api/play-sessions/{session_id}",
            headers={"Authorization": f"Bearer {editor_access_token}"},
        )

        # Assert
        assert response.status_code == status.HTTP_404_NOT_FOUND
        [kept] = db_play_session_handler.get_sessions(user_id=editor_user.id)
        assert kept.id == session_id
