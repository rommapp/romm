"""Failed sign-ins, logged for tools like fail2ban and kept in the audit log."""

import hashlib
import hmac
from typing import Final, Literal

from starlette.requests import HTTPConnection

from config import ROMM_AUTH_SECRET_KEY
from handler.audit_handler import (
    AuditActor,
    claim_once,
    client_ip,
    record,
    release_claim,
    within_budget,
)
from handler.database import db_user_handler
from logger.logger import log
from models.audit_event import AuditAction
from models.user import User

# Failed sign-ins from one address for one username within this window are one attempt.
LOGIN_FAILURE_WINDOW_SECONDS: Final = 60
# At most this many failed sign-ins are recorded per address each window, so a
# client cycling usernames can't flood the log.
LOGIN_FAILURES_PER_ADDRESS: Final = 20
LOGIN_FAILURE_ADDRESS_WINDOW_SECONDS: Final = 10 * 60
# The same refused Basic credentials from one address within this window are one failure.
BASIC_FAILURE_WINDOW_SECONDS: Final = 5 * 60

# "basic" is a password sent with a request to any route, and "confirm" the
# current password an account edit asks for.
LoginMethod = Literal["password", "token", "oidc", "basic", "confirm"]
LoginFailureReason = Literal["credentials", "disabled"]


def _keyed_digest(text: str, length: int) -> str:
    """The start of a hash only this server can compute, so guesses can't be checked against it."""
    digest = hmac.new(ROMM_AUTH_SECRET_KEY.encode(), text.encode(), hashlib.sha256)
    return digest.hexdigest()[:length]


def _log_safe(value: str) -> str:
    """The value as one log token, with whitespace and control characters escaped."""
    return "".join(
        c if c.isprintable() and not c.isspace() else f"\\x{ord(c):02x}" for c in value
    )


def _log_login_failure(
    ip_address: str | None,
    username: str | None,
    user: User | None,
    method: LoginMethod,
    reason: LoginFailureReason,
) -> None:
    """Log every failed sign-in on one parseable line, for tools like fail2ban."""
    # A name matching no account may be a mistyped password, so it is logged as
    # a keyed hash that still lets repeats of one name be matched.
    if user:
        name = _log_safe(user.username)
    elif username:
        name = f"unknown:{_keyed_digest(username, 12)}"
    else:
        name = "-"
    log.warning(
        f"auth.login_failed method={method} reason={reason} "
        f"username={name} ip={ip_address or '-'}"
    )


def record_login_failure(
    conn: HTTPConnection,
    username: str | None,
    method: LoginMethod,
    reason: LoginFailureReason,
) -> None:
    ip_address = client_ip(conn)
    user = db_user_handler.get_user_by_username(username) if username else None
    _log_login_failure(ip_address, username, user, method, reason)
    key = f"login_failed:{ip_address}:{username}"
    if not claim_once(key, LOGIN_FAILURE_WINDOW_SECONDS) or not within_budget(
        f"login_failed:{ip_address}",
        LOGIN_FAILURES_PER_ADDRESS,
        LOGIN_FAILURE_ADDRESS_WINDOW_SECONDS,
    ):
        return
    # A name that matches no account may be a password typed in the wrong box,
    # so only an account's own name is kept.
    if not record(
        AuditAction.AUTH_LOGIN_FAILED,
        (
            AuditActor.for_user(user, ip_address=ip_address)
            if user
            else AuditActor.anonymous(ip_address)
        ),
        data={
            "username": user.username if user else None,
            "method": method,
            "reason": reason,
        },
    ):
        release_claim(key)


def record_basic_failure(
    conn: HTTPConnection,
    username: str,
    password: str,
    reason: LoginFailureReason,
) -> None:
    """Record a refused Basic credential, once per window for the same one."""
    # These clients send it with every request, so each would log a line. The
    # password's digest is too short to recover it from.
    if claim_once(
        f"basic_failed:{client_ip(conn)}:{username}:{_keyed_digest(password, 8)}",
        BASIC_FAILURE_WINDOW_SECONDS,
    ):
        record_login_failure(conn, username, "basic", reason)
