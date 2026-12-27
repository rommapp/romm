import json
import secrets
from collections.abc import Iterable
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import HTTPException, Request, status
from starlette.authentication import AuthCredentials

from endpoints.responses.client_token import (
    ClientTokenAdminSchema,
    ClientTokenCreateSchema,
    ClientTokenSchema,
)
from handler.audit_handler import AuditTarget, record
from handler.auth.base_handler import auth_handler
from handler.auth.constants import DEVICE_EXCLUDED_SCOPES
from handler.auth.hybrid_auth import resolve_client_token
from handler.database import db_client_token_handler, db_user_handler
from handler.redis_handler import sync_cache
from models.audit_event import AuditAction, AuditTargetType
from models.client_token import ClientToken
from utils.auth import request_client_token_id, token_reaches_device
from utils.rate_limit import enforce_rate_limit, get_client_ip

PAIR_CODE_LENGTH = 8
PAIR_CODE_TTL_SECONDS = 60
RATE_LIMIT_MAX_ATTEMPTS = 5
RATE_LIMIT_WINDOW_SECONDS = 60
PAIR_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"

EXPIRY_MAP = {
    "30d": timedelta(days=30),
    "90d": timedelta(days=90),
    "1y": timedelta(days=365),
}


def generate_pair_code() -> str:
    return "".join(secrets.choice(PAIR_ALPHABET) for _ in range(PAIR_CODE_LENGTH))


def parse_expiry(expires_in: str | None) -> datetime | None:
    if expires_in is None or expires_in == "never":
        return None
    delta = EXPIRY_MAP.get(expires_in)
    if delta is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Invalid expires_in value: {expires_in}. "
            f"Valid values: {', '.join(EXPIRY_MAP.keys())}, never",
        )
    return datetime.now(timezone.utc) + delta


def validate_scopes(requested: Iterable[str], caller_scopes: Iterable[str]) -> None:
    """Reject scopes the caller doesn't hold, so a token can't mint a broader one.

    Args:
        caller_scopes: ``request.auth.scopes``, which for a client or OAuth token
            is the token's scopes rather than the whole account's.
    """
    invalid = set(requested) - {str(s) for s in caller_scopes}
    if invalid:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Requested scopes exceed your permissions: "
            f"{', '.join(sorted(invalid))}",
        )


def validate_token_within_caller(request: Request, token: ClientToken) -> None:
    """Reject acting on a token that grants scopes the caller doesn't hold."""
    validate_scopes(token.effective_scopes(request.user), request.auth.scopes)


def validate_token_device(request: Request, token: ClientToken) -> None:
    """Hide tokens of other devices, and unbound ones, from a device-bound token."""
    if not token_reaches_device(request, token.device_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Token not found",
        )


def refresh_token_caller(request: Request) -> None:
    """Reload the scopes of the client token making the request, with a 401 once it stops working."""
    # Authentication runs before the body arrives, so a caller can hold a request open
    # while its token is disabled, narrowed or regenerated.
    if request_client_token_id(request) is None:
        return
    identity = resolve_client_token(request.headers["Authorization"].split()[1])
    if identity is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
            headers={"WWW-Authenticate": "Bearer"},
        )
    request.scope["auth"] = AuthCredentials(identity.scopes)


def validate_token_enabled(token: ClientToken) -> None:
    """Reject pairing a disabled token, whose new secret would be refused everywhere."""
    if not token.enabled:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Token is disabled",
        )


def validate_added_scopes(
    request: Request, token: ClientToken, added: set[str]
) -> None:
    """Reject scopes the caller doesn't hold, or that a device-bound token can't use."""
    validate_scopes(added, request.auth.scopes)
    excluded = added & DEVICE_EXCLUDED_SCOPES
    if token.device_id is not None and excluded:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"A device can't hold these scopes: {', '.join(sorted(excluded))}",
        )


def record_token_event(
    request: Request,
    action: AuditAction,
    token: ClientToken,
    data: dict[str, Any] | None = None,
) -> None:
    record(
        action,
        request,
        AuditTarget(AuditTargetType.CLIENT_TOKEN, token.id, token.name),
        {"owner_id": token.user_id, "scopes": token.scopes.split(), **(data or {})},
    )


def validate_token_reissue(request: Request, token: ClientToken) -> None:
    """Reject re-issuing a token's secret unless the caller holds every scope it stores.

    A stored scope the account has lost comes back if the account regains it.
    """
    validate_scopes(token.scopes.split(), request.auth.scopes)


def check_rate_limit(request: Request) -> None:
    enforce_rate_limit(
        f"client-token-rate:{get_client_ip(request)}",
        max_requests=RATE_LIMIT_MAX_ATTEMPTS,
        window_seconds=RATE_LIMIT_WINDOW_SECONDS,
        detail="Too many exchange attempts. Try again later.",
    )


def build_create_schema(token: ClientToken, raw_token: str) -> ClientTokenCreateSchema:
    return ClientTokenCreateSchema(
        id=token.id,
        name=token.name,
        scopes=token.scopes.split(),
        enabled=token.enabled,
        expires_at=token.expires_at,
        last_used_at=token.last_used_at,
        created_at=token.created_at,
        user_id=token.user_id,
        device_id=token.device_id,
        raw_token=raw_token,
    )


def build_schema(token: ClientToken) -> ClientTokenSchema:
    return ClientTokenSchema(
        id=token.id,
        name=token.name,
        scopes=token.scopes.split(),
        enabled=token.enabled,
        expires_at=token.expires_at,
        last_used_at=token.last_used_at,
        created_at=token.created_at,
        user_id=token.user_id,
        device_id=token.device_id,
    )


def build_admin_schema(token: ClientToken) -> ClientTokenAdminSchema:
    return ClientTokenAdminSchema(
        id=token.id,
        name=token.name,
        scopes=token.scopes.split(),
        enabled=token.enabled,
        expires_at=token.expires_at,
        last_used_at=token.last_used_at,
        created_at=token.created_at,
        user_id=token.user_id,
        device_id=token.device_id,
        username=token.user.username,
        user_avatar_path=token.user.avatar_path,
        user_updated_at=token.user.updated_at,
    )


def exchange(request: Request, code: str) -> ClientTokenCreateSchema:
    check_rate_limit(request)

    normalized = code.replace("-", "").upper()
    redis_key = f"pair:{normalized}"
    data = sync_cache.getdel(redis_key)
    if not data:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Invalid or expired pairing code",
        )
    params = json.loads(data)

    user = db_user_handler.get_user(params["user_id"])
    if user is None or not user.enabled:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Token owner is disabled",
        )

    existing = db_client_token_handler.get_token(
        token_id=params["token_id"], user_id=params["user_id"]
    )
    if existing is not None:
        validate_token_enabled(existing)

    raw_token = auth_handler.generate_client_token()
    new_hash = auth_handler.hash_client_token(raw_token)

    token = db_client_token_handler.update_hashed_token(
        token_id=params["token_id"],
        new_hash=new_hash,
        user_id=params["user_id"],
    )
    if token is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Token no longer exists",
        )

    return build_create_schema(token, raw_token)
