"""The RetroAchievements login a user links in RomM, kept sealed on the user."""

from dataclasses import dataclass, field
from typing import Final, Literal

import httpx2

from adapters.services.provider_http import send_request
from handler.audit_handler import AuditActor, AuditTarget, record
from handler.database import db_user_handler
from logger.logger import log
from models.audit_event import AuditAction
from models.user import User
from utils import get_version
from utils.secret_box import UnsealError, seal, unseal

RA_CONNECT_URL: Final = "https://retroachievements.org/dorequest.php"
RA_LOGIN_TIMEOUT_SECONDS: Final[float] = 10
# A login2 answer is a few hundred bytes; anything far larger is not one.
_MAX_REPLY_BYTES: Final = 64 * 1024


@dataclass(frozen=True)
class Linked:
    """RA accepted the login. Holds RA's spelling of the username and the Connect token."""

    username: str
    token: str = field(repr=False)


@dataclass(frozen=True)
class Rejected:
    """RA refused the login, for a wrong password, an unknown or locked account, or an unverified email."""

    code: str | None


@dataclass(frozen=True)
class Unreachable:
    """RA could not be reached, or its reply was unusable."""

    reason: Literal["timeout", "network", "bad_reply"]


LoginOutcome = Linked | Rejected | Unreachable


def user_agent() -> str:
    """Return the user agent RomM sends to RA, in the form RA asks of third-party clients."""
    return f"RomM/{get_version()} (Server)"


async def _post_login2(username: str, password: str) -> httpx2.Response:
    # A form body keeps the password out of URLs, access logs and exception text.
    return await send_request(
        "POST",
        RA_CONNECT_URL,
        request_timeout=RA_LOGIN_TIMEOUT_SECONDS,
        data={"r": "login2", "u": username, "p": password},
        headers={"user-agent": user_agent()},
        follow_redirects=False,
    )


def _read_reply(response: httpx2.Response, username: str) -> LoginOutcome:
    """Turn the login2 reply into an outcome, judged by its `Success` field rather than the HTTP status."""
    body: object = None
    if len(response.content) <= _MAX_REPLY_BYTES:
        try:
            body = response.json()
        except ValueError:
            body = None
    if isinstance(body, dict) and body.get("Success") is True:
        login = usable_login({"username": body.get("User"), "token": body.get("Token")})
        if login is not None:
            return Linked(**login)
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
        except TimeoutError:
            log.warning("RetroAchievements login for %s timed out", username)
            return Unreachable("timeout")
        except httpx2.ConnectError:
            if attempt == 1:
                continue
            log.warning("RetroAchievements login for %s could not connect", username)
            return Unreachable("network")
        except httpx2.HTTPError as exc:
            # Log only the type, since an httpx message can quote the request.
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
    """Log in to RA as `username` and, on success, store the sealed login and RA's spelling of the name on `user`."""
    outcome = await ra_connect_login(username, password)
    if not isinstance(outcome, Linked):
        return outcome
    if not db_user_handler.set_ra_link(
        user.id,
        outcome.username,
        seal({"username": outcome.username, "token": outcome.token}),
    ):
        return outcome
    record(AuditAction.USER_RA_LOGIN_SET, actor, AuditTarget.of_user(user))
    return outcome


def unlink(user: User, actor: AuditActor) -> bool:
    """Drop the stored login but keep `ra_username` and progression. Returns whether a login was dropped."""
    if user.ra_login_sealed is None:
        return False
    # Clear only an unchanged value, so a link stored in the meantime survives.
    if not db_user_handler.clear_ra_login_sealed(user.id, user.ra_login_sealed):
        return False
    record(AuditAction.USER_RA_LOGIN_CLEAR, actor, AuditTarget.of_user(user))
    return True


def ra_login_for_activate(user: User) -> dict[str, str] | None:
    """Return the login to send on activate, or None if no usable login is stored."""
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
    """Return `value` as a login if its username and token are non-empty strings, or None otherwise."""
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
    """Drop the stored login unless it is for `ra_username`, compared without case as RA does."""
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
    # Clear only the value checked above, so a login stored since then survives.
    return db_user_handler.clear_ra_login_sealed(user_id, user.ra_login_sealed)
