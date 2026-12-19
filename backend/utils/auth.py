import secrets
import uuid
from datetime import datetime, timezone
from typing import Any, Final

from fastapi import HTTPException, Request, status
from starlette.requests import HTTPConnection
from ua_parser import Result as UAResult
from ua_parser import parse as parse_ua

from handler.auth.constants import Scope
from handler.database import db_device_handler
from handler.redis_handler import as_text, async_cache
from logger.formatter import CYAN
from logger.formatter import highlight as hl
from logger.logger import log
from models.device import KNOWN_DEVICES, Device
from models.user import User
from utils import json_module


def token_device_id(conn: HTTPConnection) -> str | None:
    """The device the request's client token is bound to, if any."""
    return getattr(conn.state, "device_id", None)


def token_reaches_device(conn: HTTPConnection, device_id: str | None) -> bool:
    """Whether the request's client token may act on this device; unbound ones reach all."""
    return token_device_id(conn) in (None, device_id)


def require_token_device(conn: HTTPConnection, device_id: str) -> None:
    """Hide every other device from a client token bound to one, as a 404."""
    if not token_reaches_device(conn, device_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Device with ID {device_id} not found",
        )


def require_unbound_token(conn: HTTPConnection, action: str) -> None:
    """Refuse a client token bound to a device with a 403 naming the ``action``."""
    if token_device_id(conn) is not None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"A device-bound token can't {action}",
        )


def require_device(
    request: Request, device_id: str, device_only: bool = False
) -> Device:
    """The caller's device, 404 when not theirs and 403 under ``device_only`` for another caller."""
    require_token_device(request, device_id)
    device = db_device_handler.get_device(device_id=device_id, user_id=request.user.id)
    if device is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Device with ID {device_id} not found",
        )
    if device_only and token_device_id(request) != device_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the device itself can do this",
        )
    return device


def resolve_device(
    request: Request,
    device_id: str | None,
    required_scope: Scope | None = None,
) -> Device | None:
    """The caller's device a sync request names, None when it names none."""
    if not device_id:
        return None

    scopes = request.auth.scopes
    if required_scope and scopes and required_scope not in scopes:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden")

    return require_device(request, device_id)


# The 403 descriptions for a `device_id` that resolve_device refuses.
DEVICE_READ_FORBIDDEN = (
    f"The request sets `device_id` without the `{Scope.DEVICES_READ}` scope."
)
DEVICE_WRITE_FORBIDDEN = (
    f"The request sets `device_id` without the `{Scope.DEVICES_WRITE}` scope."
)


def request_client_token_id(conn: HTTPConnection) -> int | None:
    """The id of the client token that authenticated the request, if any."""
    return getattr(conn.state, "client_token_id", None)


def current_device_id(conn: HTTPConnection) -> str | None:
    """The device a request comes from: its client token's, or else its web session's."""
    return token_device_id(conn) or (conn.scope.get("session") or {}).get("device_id")


# Long enough for a slow handshake, short enough that a leaked ticket is useless.
SOCKET_TICKET_TTL_SECONDS: Final = 30


def _socket_ticket_key(ticket: str) -> str:
    return f"socket_ticket:{ticket}"


async def issue_socket_ticket(session_id: str) -> str:
    """A single-use ticket that lets one socket handshake act as this login session."""
    ticket = secrets.token_urlsafe(32)
    await async_cache.set(
        _socket_ticket_key(ticket), session_id, ex=SOCKET_TICKET_TTL_SECONDS
    )
    return ticket


async def get_session_from_ticket(auth: Any) -> dict[str, Any]:
    """Redeem the ticket in a socket handshake's auth payload for its login session.

    Sockets don't read the session cookie: a browser sends it from any origin
    on the same site, while only a page served by RomM can read a ticket.
    """
    ticket = auth.get("ticket") if isinstance(auth, dict) else None
    if not isinstance(ticket, str) or not ticket:
        return {}

    session_id = await async_cache.getdel(_socket_ticket_key(ticket))
    if not session_id:
        return {}
    session_id = as_text(session_id)

    session_data = await async_cache.get(f"session:{session_id}")
    if not session_data:
        return {}
    try:
        session = json_module.loads(session_data)
    except Exception:  # noqa: BLE001 - malformed session is "no session"
        return {}
    return {**session, "session_id": session_id}


def _get_device_name(user_agent: UAResult) -> str | None:
    """Extract stable browser + OS family from a User-Agent string.

    Returns something like "Chrome on Mac OS X" or "Firefox on Windows"
    which won't change across browser version updates.
    """
    browser = user_agent.user_agent.family if user_agent.user_agent else None
    os = user_agent.os.family if user_agent.os else None

    if browser and os:
        return f"{browser} on {os}"
    if browser:
        return browser

    return os or "Web Browser"


def create_or_find_web_device(request: Request, user: User) -> Device:
    """Find or create a web browser device for the given user.

    Uses parsed browser/OS family + client IP as fingerprint to avoid
    creating duplicate devices for the same browser.
    """
    device_type = KNOWN_DEVICES["web"]

    user_agent = parse_ua(request.headers.get("user-agent", ""))
    client_version = user_agent.user_agent.major if user_agent.user_agent else None
    ip_address = request.client.host if request.client else None

    existing = db_device_handler.get_device_by_fingerprint(
        user_id=user.id,
        ip_address=ip_address,
        platform=device_type.platform,
    )
    if existing:
        db_device_handler.update_last_seen(device_id=existing.id, user_id=user.id)
        return existing

    device = Device(
        id=str(uuid.uuid4()),
        user_id=user.id,
        name=_get_device_name(user_agent),
        platform=device_type.platform,
        client=device_type.client,
        client_version=client_version,
        sync_mode=device_type.sync_mode,
        ip_address=ip_address,
        last_seen=datetime.now(timezone.utc),
    )
    device = db_device_handler.add_device(device)
    log.info(
        f"Auto-created web device {device.id} for user {hl(user.username, color=CYAN)}"
    )
    return device
