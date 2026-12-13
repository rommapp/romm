import logging

import httpx2
import pytest
from cryptography.fernet import Fernet
from tests.audit_events import recorded_events
from tests.ra_connect_stub import (
    INVALID_CREDENTIALS,
    RA_PASSWORD,
    RA_TOKEN,
    RA_USER,
    UNVERIFIED_EMAIL,
    json_reply,
    ra_connect,
    success,
)

from handler.audit_handler import AuditActor
from handler.database import db_user_handler
from islands.streaming.containers.ra_login import (
    RA_CONNECT_URL,
    Linked,
    LoginOutcome,
    Rejected,
    Unreachable,
    drop_ra_login_not_for,
    link,
    ra_connect_login,
    ra_login_for_activate,
    unlink,
)
from models.user import User
from utils import get_version
from utils.secret_box import seal, unseal


def _user(user_id: int) -> User:
    user = db_user_handler.get_user(user_id)
    assert user is not None
    return user


def _store(user_id: int, username: str = "alice", token: str = RA_TOKEN) -> None:
    db_user_handler.update_user(
        user_id, {"ra_login_sealed": seal({"username": username, "token": token})}
    )


async def _link(user: User, username: str = "alice") -> LoginOutcome:
    return await link(user, username, RA_PASSWORD, AuditActor.for_user(user))


# ── login2 client ───────────────────────────────────────────────────────────


async def test_login2_posts_a_form_with_ras_user_agent():
    with ra_connect(json_reply(success())) as stub:
        outcome = await ra_connect_login("alice", RA_PASSWORD)

    assert outcome == Linked(RA_USER, RA_TOKEN)
    [request] = stub.requests
    assert request.method == "POST"
    assert str(request.url) == RA_CONNECT_URL
    assert request.url.query == b""
    assert RA_PASSWORD not in str(request.url)
    assert request.headers["content-type"] == "application/x-www-form-urlencoded"
    assert stub.form() == {"r": ["login2"], "u": ["alice"], "p": [RA_PASSWORD]}
    assert request.headers["user-agent"] == f"RomM/{get_version()} (Server)"


def test_a_linked_outcome_never_shows_its_token():
    assert RA_TOKEN not in repr(Linked(RA_USER, RA_TOKEN))


@pytest.mark.parametrize(
    ("reply", "code"),
    [
        pytest.param(INVALID_CREDENTIALS, "invalid_credentials", id="invalid"),
        pytest.param(UNVERIFIED_EMAIL, "access_denied", id="unverified"),
        pytest.param({"Success": False}, None, id="bare-failure"),
    ],
)
async def test_a_refusal_is_rejected_and_never_retried(reply, code):
    with ra_connect(json_reply(reply, status=reply.get("Status", 200))) as stub:
        assert await ra_connect_login("alice", RA_PASSWORD) == Rejected(code)

    assert len(stub.requests) == 1


async def test_a_refusal_is_read_from_the_body_not_the_status_line():
    with ra_connect(json_reply(INVALID_CREDENTIALS, status=200)):
        assert await ra_connect_login("alice", RA_PASSWORD) == Rejected(
            "invalid_credentials"
        )


@pytest.mark.parametrize(
    "reply",
    [
        pytest.param(httpx2.Response(200, text="<html>oops</html>"), id="not-json"),
        pytest.param(httpx2.Response(502, text="Bad Gateway"), id="gateway"),
        pytest.param(json_reply([1, 2]), id="not-an-object"),
        pytest.param(json_reply({"Success": True, "User": "a"}), id="no-token"),
        pytest.param(json_reply({"Success": "yes"}), id="no-success-flag"),
        pytest.param(httpx2.Response(200, content=b"{" * 70_000), id="oversized"),
    ],
)
async def test_an_unreadable_reply_is_unreachable(reply):
    with ra_connect(reply):
        assert await ra_connect_login("alice", RA_PASSWORD) == Unreachable("bad_reply")


async def test_a_timeout_is_not_retried():
    with ra_connect(httpx2.ReadTimeout("slow")) as stub:
        assert await ra_connect_login("alice", RA_PASSWORD) == Unreachable("timeout")

    assert len(stub.requests) == 1


async def test_a_connection_error_is_retried_once():
    with ra_connect(httpx2.ConnectError("refused"), json_reply(success())) as stub:
        assert await ra_connect_login("alice", RA_PASSWORD) == Linked(RA_USER, RA_TOKEN)

    assert len(stub.requests) == 2


async def test_two_connection_errors_are_unreachable():
    with ra_connect(
        httpx2.ConnectError("refused"), httpx2.ConnectError("refused")
    ) as stub:
        assert await ra_connect_login("alice", RA_PASSWORD) == Unreachable("network")

    assert len(stub.requests) == 2


async def test_another_transport_error_is_unreachable_without_a_retry():
    with ra_connect(httpx2.RemoteProtocolError("reset")) as stub:
        assert await ra_connect_login("alice", RA_PASSWORD) == Unreachable("network")

    assert len(stub.requests) == 1


# ── link ────────────────────────────────────────────────────────────────────


async def test_linking_seals_only_the_username_and_token(admin_user: User):
    with ra_connect(json_reply(success())):
        outcome = await _link(_user(admin_user.id))

    assert isinstance(outcome, Linked)
    stored = _user(admin_user.id)
    assert stored.ra_login_sealed is not None
    assert RA_TOKEN not in stored.ra_login_sealed
    assert RA_PASSWORD not in stored.ra_login_sealed
    assert unseal(stored.ra_login_sealed) == {"username": RA_USER, "token": RA_TOKEN}
    assert stored.ra_username == RA_USER


async def test_linking_takes_ras_spelling_of_the_account(admin_user: User):
    db_user_handler.update_user(admin_user.id, {"ra_username": "alice_ra"})

    with ra_connect(json_reply(success(user="Alice_RA"))):
        await _link(_user(admin_user.id), "alice_ra")

    assert _user(admin_user.id).ra_username == "Alice_RA"


async def test_linking_keeps_progression_for_the_same_account(admin_user: User):
    progression = {"count": 1, "results": []}
    db_user_handler.update_user(
        admin_user.id, {"ra_username": RA_USER, "ra_progression": progression}
    )

    with ra_connect(json_reply(success())):
        await _link(_user(admin_user.id))

    assert _user(admin_user.id).ra_progression == progression


async def test_linking_keeps_progression_when_ra_only_respells_the_account(
    admin_user: User,
):
    progression = {"count": 1, "results": []}
    db_user_handler.update_user(
        admin_user.id, {"ra_username": "alice_ra", "ra_progression": progression}
    )

    with ra_connect(json_reply(success(user="Alice_RA"))):
        await _link(_user(admin_user.id), "alice_ra")

    stored = _user(admin_user.id)
    assert stored.ra_username == "Alice_RA"
    assert stored.ra_progression == progression


async def test_linking_another_account_drops_the_old_progression(admin_user: User):
    db_user_handler.update_user(
        admin_user.id,
        {"ra_username": "bob", "ra_progression": {"count": 1, "results": []}},
    )

    with ra_connect(json_reply(success())):
        await _link(_user(admin_user.id))

    assert _user(admin_user.id).ra_progression == {}


async def test_linking_judges_the_progression_reset_on_the_current_row(
    admin_user: User,
):
    # The caller's copy still names the RA account, but while the login2 call
    # was in flight another link moved the row to bob and synced his progression.
    db_user_handler.update_user(admin_user.id, {"ra_username": RA_USER})
    stale = _user(admin_user.id)
    db_user_handler.update_user(
        admin_user.id,
        {"ra_username": "bob", "ra_progression": {"count": 1, "results": []}},
    )
    assert stale.ra_username == RA_USER

    with ra_connect(json_reply(success())):
        await _link(stale)

    stored = _user(admin_user.id)
    assert stored.ra_username == RA_USER
    assert stored.ra_progression == {}


async def test_linking_keeps_the_rows_progression_when_a_stale_copy_differs(
    admin_user: User,
):
    progression = {"count": 1, "results": []}
    stale = _user(admin_user.id)
    db_user_handler.update_user(
        admin_user.id, {"ra_username": RA_USER, "ra_progression": progression}
    )
    assert stale.ra_username != RA_USER

    with ra_connect(json_reply(success())):
        await _link(stale)

    assert _user(admin_user.id).ra_progression == progression


def test_set_ra_link_writes_nothing_for_a_missing_user():
    assert db_user_handler.set_ra_link(987654, RA_USER, "sealed") is False


async def test_linking_a_user_deleted_meanwhile_records_no_event(admin_user: User):
    stale = _user(admin_user.id)
    stale.id = 987654

    with ra_connect(json_reply(success())):
        await _link(stale)

    assert [e for e in recorded_events() if e.action == "user.ra_login_set"] == []


async def test_linking_again_replaces_the_login(admin_user: User):
    with ra_connect(
        json_reply(success(user="Alice_RA", token="first-token")),
        json_reply(success(user="Bob_RA", token="second-token")),
    ):
        await _link(_user(admin_user.id), "alice")
        await _link(_user(admin_user.id), "bob")

    stored = _user(admin_user.id)
    assert ra_login_for_activate(stored) == {
        "username": "Bob_RA",
        "token": "second-token",
    }
    assert stored.ra_username == "Bob_RA"


async def test_linking_records_a_set_event_with_no_data(admin_user: User):
    with ra_connect(json_reply(success())):
        await _link(_user(admin_user.id))

    [event] = [e for e in recorded_events() if e.action == "user.ra_login_set"]
    assert event.actor_id == admin_user.id
    assert event.target_id == str(admin_user.id)
    assert not event.data
    assert RA_TOKEN not in str(vars(event))
    assert RA_PASSWORD not in str(vars(event))


@pytest.mark.parametrize(
    "reply",
    [
        pytest.param(json_reply(INVALID_CREDENTIALS, status=401), id="wrong-password"),
        pytest.param(json_reply(INVALID_CREDENTIALS, status=401), id="unknown-user"),
        pytest.param(json_reply({"Success": False}), id="success-false"),
        pytest.param(json_reply(UNVERIFIED_EMAIL, status=403), id="unverified"),
        pytest.param(httpx2.Response(200, text="<html/>"), id="not-json"),
        pytest.param(httpx2.ReadTimeout("slow"), id="timeout"),
        pytest.param(httpx2.ConnectError("refused"), id="connection-error"),
    ],
)
async def test_a_failed_link_changes_nothing(admin_user: User, caplog, reply):
    _store(admin_user.id, "old", "old-token")
    db_user_handler.update_user(admin_user.id, {"ra_username": "old"})
    before = _user(admin_user.id)

    with caplog.at_level(logging.DEBUG, logger="romm"):
        # A connection error is retried once, so it is answered twice.
        with ra_connect(reply, reply):
            outcome = await _link(before)

    assert not isinstance(outcome, Linked)
    after = _user(admin_user.id)
    assert after.ra_login_sealed == before.ra_login_sealed
    assert after.ra_username == "old"
    assert [e for e in recorded_events() if e.action == "user.ra_login_set"] == []
    assert RA_PASSWORD not in caplog.text


async def test_the_link_logs_neither_password_nor_token(admin_user: User, caplog):
    with caplog.at_level(logging.DEBUG):
        with ra_connect(json_reply(success())):
            await _link(_user(admin_user.id))
        with ra_connect(json_reply(INVALID_CREDENTIALS, status=401)):
            await _link(_user(admin_user.id))
        unlink(_user(admin_user.id), AuditActor.for_user(admin_user))

    assert RA_PASSWORD not in caplog.text
    assert RA_TOKEN not in caplog.text


async def test_a_refusal_logs_the_code_and_username(admin_user: User, caplog):
    with caplog.at_level(logging.INFO, logger="romm"):
        with ra_connect(json_reply(INVALID_CREDENTIALS, status=401)):
            await _link(_user(admin_user.id))

    assert "invalid_credentials" in caplog.text
    assert "alice" in caplog.text
    assert "Invalid user/password" not in caplog.text


# ── unlink ──────────────────────────────────────────────────────────────────


def test_unlinking_nulls_the_login_and_keeps_the_account(admin_user: User):
    progression = {"count": 1, "results": []}
    db_user_handler.update_user(
        admin_user.id, {"ra_username": "alice", "ra_progression": progression}
    )
    _store(admin_user.id)

    assert unlink(_user(admin_user.id), AuditActor.for_user(admin_user)) is True

    stored = _user(admin_user.id)
    assert stored.ra_login_sealed is None
    assert stored.ra_username == "alice"
    assert stored.ra_progression == progression
    [event] = [e for e in recorded_events() if e.action == "user.ra_login_clear"]
    assert event.actor_id == admin_user.id
    assert not event.data


def test_unlinking_twice_records_one_event(admin_user: User):
    _store(admin_user.id)
    actor = AuditActor.for_user(admin_user)

    assert unlink(_user(admin_user.id), actor) is True
    assert unlink(_user(admin_user.id), actor) is False

    assert len([e for e in recorded_events() if e.action == "user.ra_login_clear"]) == 1


def test_unlinking_keeps_a_login_linked_after_the_read(admin_user: User):
    _store(admin_user.id, "alice")
    stale = _user(admin_user.id)
    _store(admin_user.id, "bob", "fresh-token")

    assert unlink(stale, AuditActor.for_user(admin_user)) is False

    assert ra_login_for_activate(_user(admin_user.id)) == {
        "username": "bob",
        "token": "fresh-token",
    }
    assert recorded_events() == []


# ── activate ────────────────────────────────────────────────────────────────


def test_no_stored_login_is_none(admin_user: User):
    assert ra_login_for_activate(_user(admin_user.id)) is None


def test_a_login_sealed_under_another_key_is_none_and_warns(admin_user: User, caplog):
    foreign = (
        Fernet(Fernet.generate_key())
        .encrypt(b'{"username": "alice", "token": "x"}')
        .decode()
    )
    db_user_handler.update_user(admin_user.id, {"ra_login_sealed": foreign})

    with caplog.at_level(logging.WARNING, logger="romm"):
        assert ra_login_for_activate(_user(admin_user.id)) is None

    assert str(admin_user.id) in caplog.text
    assert foreign not in caplog.text


@pytest.mark.parametrize(
    "value",
    [
        {"username": "alice"},
        {"token": RA_TOKEN},
        {"username": "", "token": RA_TOKEN},
        {"username": 1, "token": RA_TOKEN},
    ],
)
def test_a_sealed_value_without_a_usable_login_is_none(admin_user: User, caplog, value):
    db_user_handler.update_user(admin_user.id, {"ra_login_sealed": seal(value)})

    with caplog.at_level(logging.WARNING, logger="romm"):
        assert ra_login_for_activate(_user(admin_user.id)) is None

    assert RA_TOKEN not in caplog.text


# ── profile edit ───────────────────────────────────────────────────────────


def test_dropping_for_another_account_clears_the_login(admin_user: User):
    _store(admin_user.id, "alice")

    assert drop_ra_login_not_for(admin_user.id, "bob") is True

    assert _user(admin_user.id).ra_login_sealed is None


def test_dropping_for_no_account_clears_the_login(admin_user: User):
    _store(admin_user.id, "alice")

    assert drop_ra_login_not_for(admin_user.id, None) is True

    assert _user(admin_user.id).ra_login_sealed is None


def test_dropping_for_the_logins_own_account_keeps_it(admin_user: User):
    _store(admin_user.id, "Alice")

    assert drop_ra_login_not_for(admin_user.id, "alice") is False

    assert ra_login_for_activate(_user(admin_user.id)) == {
        "username": "Alice",
        "token": RA_TOKEN,
    }


def test_dropping_keeps_a_login_stored_after_the_read(
    admin_user: User, monkeypatch: pytest.MonkeyPatch
):
    """A link for the new name can land between the read and the clear."""
    _store(admin_user.id, "alice")
    stale = _user(admin_user.id)
    _store(admin_user.id, "bob", "fresh-token")
    monkeypatch.setattr(db_user_handler, "get_user", lambda _id: stale)

    assert drop_ra_login_not_for(admin_user.id, "bob") is False

    monkeypatch.undo()
    assert ra_login_for_activate(_user(admin_user.id)) == {
        "username": "bob",
        "token": "fresh-token",
    }
