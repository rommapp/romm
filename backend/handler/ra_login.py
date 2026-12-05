"""The RetroAchievements login a user links in RomM, kept sealed on the user."""

import asyncio
from dataclasses import dataclass, field
from typing import Final, Literal

import httpx2

from handler.audit_handler import AuditActor, AuditTarget, record
from handler.database import db_user_handler
from logger.logger import log
from models.audit_event import AuditAction
from models.user import User
from utils import get_version
from utils.context import ctx_httpx_client
from utils.secret_box import UnsealError, seal, unseal

RA_CONNECT_URL: Final = "https://retroachievements.org/dorequest.php"
RA_LOGIN_TIMEOUT_SECONDS: Final[float] = 10
# A login2 answer is a few hundred bytes; anything far larger is not one.
_MAX_REPLY_BYTES: Final = 64 * 1024


@dataclass(frozen=True)
class Linked:
    """RA accepted the login: its spelling of the account and the Connect token."""

    username: str
    token: str = field(repr=False)


@dataclass(frozen=True)
class Rejected:
    """RA refused the login: wrong password, unknown or locked account, unverified email."""

    code: str | None


@dataclass(frozen=True)
class Unreachable:
    """RA could not be asked, or gave no usable answer."""

    reason: Literal["timeout", "network", "bad_reply"]


LoginOutcome = Linked | Rejected | Unreachable


def user_agent() -> str:
    """How RomM names itself to RA, as its rules for third-party clients ask."""
    return f"RomM/{get_version()} (Server)"


async def _post_login2(username: str, password: str) -> httpx2.Response:
    # A form body, so the password is in no URL, access log or exception text.
    async with asyncio.timeout(RA_LOGIN_TIMEOUT_SECONDS):
        return await ctx_httpx_client.get().post(
            RA_CONNECT_URL,
            data={"r": "login2", "u": username, "p": password},
            headers={"user-agent": user_agent()},
            timeout=RA_LOGIN_TIMEOUT_SECONDS,
            follow_redirects=False,
        )


def _read_reply(response: httpx2.Response, username: str) -> LoginOutcome:
    """The login2 reply as an outcome, read from `Success`, not the status line."""
    body: object = None
    if len(response.content) <= _MAX_REPLY_BYTES:
        try:
            body = response.json()
        except ValueError:
            body = None
    if isinstance(body, dict) and body.get("Success") is True:
        user = body.get("User")
        token = body.get("Token")
        if isinstance(user, str) and user and isinstance(token, str) and token:
            return Linked(user, token)
    elif isinstance(body, dict) and body.get("Success") is False:
        code = body.get("Code")
        code = code if isinstance(code, str) else None
        log.info("RetroAchievements refused the login for %s, code %s", username, code)
        return Rejected(code)
    log.warning(
        "RetroAchievements login for %s got an unreadable reply, status %s",
        username,
        response.status_code,
    )
    return Unreachable("bad_reply")


async def ra_connect_login(username: str, password: str) -> LoginOutcome:
    """Ask RA Connect `login2` for the account's token.

    A refusal is never retried; a connection that fails before any answer is
    tried once more. The password, the request and the raw reply are never logged.
    """
    for attempt in (1, 2):
        try:
            response = await _post_login2(username, password)
        except TimeoutError, httpx2.TimeoutException:
            log.warning("RetroAchievements login for %s timed out", username)
            return Unreachable("timeout")
        except httpx2.ConnectError:
            if attempt == 1:
                continue
            log.warning("RetroAchievements login for %s could not connect", username)
            return Unreachable("network")
        except httpx2.HTTPError as exc:
            # The type alone: an httpx message can quote the request.
            log.warning(
                "RetroAchievements login for %s failed, %s",
                username,
                type(exc).__name__,
            )
            return Unreachable("network")
        return _read_reply(response, username)
    raise AssertionError("unreachable")  # pragma: no cover


async def link(
    user: User, username: str, password: str, actor: AuditActor
) -> LoginOutcome:
    """Log in to RA as `username`; on success store the sealed login on `user`.

    `ra_username` becomes RA's spelling of the account. On any failure nothing
    about the user changes. The password is used for the one call only.
    """
    outcome = await ra_connect_login(username, password)
    if not isinstance(outcome, Linked):
        return outcome
    data: dict[str, object] = {
        "ra_login_sealed": seal({"username": outcome.username, "token": outcome.token}),
        "ra_username": outcome.username,
    }
    if outcome.username != user.ra_username:
        # The synced progression belongs to the previously linked profile.
        data["ra_progression"] = {}
    db_user_handler.update_user(user.id, data)
    record(AuditAction.USER_RA_LOGIN_SET, actor, AuditTarget.of_user(user))
    return outcome


def unlink(user: User, actor: AuditActor) -> bool:
    """Drop the stored login, keeping `ra_username` and progression; whether one was dropped."""
    if user.ra_login_sealed is None:
        return False
    # Compare-and-clear, so a link that lands meanwhile survives.
    if not db_user_handler.clear_ra_login_sealed(user.id, user.ra_login_sealed):
        return False
    record(AuditAction.USER_RA_LOGIN_CLEAR, actor, AuditTarget.of_user(user))
    return True


def ra_login_for_activate(user: User) -> dict[str, str] | None:
    """The login to send on activate, or None when there is none usable."""
    if not user.ra_login_sealed:
        return None
    try:
        value = unseal(user.ra_login_sealed)
    except UnsealError:
        log.warning(
            "could not unseal the stored RetroAchievements login of user %s", user.id
        )
        return None
    login = usable_login(value)
    if login is None:
        log.warning(
            "the stored RetroAchievements login of user %s is not usable", user.id
        )
    return login


def usable_login(value: object) -> dict[str, str] | None:
    """`value` as a login, or None unless its username and token are non-empty strings."""
    if not isinstance(value, dict):
        return None
    username = value.get("username")
    token = value.get("token")
    if not (
        isinstance(username, str) and username and isinstance(token, str) and token
    ):
        return None
    return {"username": username, "token": token}


def drop_ra_login_not_for(user_id: int, ra_username: str | None) -> bool:
    """Drop the stored login unless it is for `ra_username`; RA names ignore case."""
    user = db_user_handler.get_user(user_id)
    if user is None or user.ra_login_sealed is None:
        return False
    login = ra_login_for_activate(user)
    if (
        login is not None
        and ra_username is not None
        and login["username"].casefold() == ra_username.casefold()
    ):
        return False
    # Only the value judged here, so a login stored since then survives.
    return db_user_handler.clear_ra_login_sealed(user_id, user.ra_login_sealed)
