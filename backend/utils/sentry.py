import json
from typing import TYPE_CHECKING, Any, Final

from config import SENTRY_DSN
from logger.formatter import redact_sensitive
from utils import get_version

if TYPE_CHECKING:
    from sentry_sdk.types import Breadcrumb, BreadcrumbHint, Event, Hint


# A value under one of these keys is masked whole, whatever its shape.
SENSITIVE_DICT_KEYS: Final = frozenset(
    {"retroachievements", "token", "password", "p", "ra_login_sealed"}
)


def _redact(value: Any) -> Any:
    """Mask sensitive values in every string of a Sentry payload, and under sensitive keys."""
    if isinstance(value, str):
        return redact_sensitive(value)
    if isinstance(value, dict):
        return {
            key: (
                "***"
                if isinstance(key, str) and key.lower() in SENSITIVE_DICT_KEYS
                else _redact(item)
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact(item) for item in value]
    return value


def _redact_body(body: str) -> Any:
    """A raw JSON request body as its parsed, masked form; any other text as a string."""
    try:
        parsed = json.loads(body)
    except ValueError:
        return redact_sensitive(body)
    return _redact(parsed)


def _redact_event(event: "Event", hint: "Hint") -> "Event":
    """Mask credentials an exception message, stack local or request body can carry."""
    redacted: Event = _redact(event)
    # Parse the raw body, not its regex-masked copy, so it is masked in one pass.
    data = event.get("request", {}).get("data")
    if isinstance(data, str):
        redacted["request"]["data"] = _redact_body(data)
    return redacted


def _redact_breadcrumb(crumb: "Breadcrumb", hint: "BreadcrumbHint") -> "Breadcrumb":
    redacted: Breadcrumb = _redact(crumb)
    return redacted


def init_sentry() -> None:
    """Start Sentry error reporting when a DSN is configured."""
    if not SENTRY_DSN:
        return

    # Imported here so a process without a DSN never loads the SDK.
    import sentry_sdk

    sentry_sdk.init(
        dsn=SENTRY_DSN,
        release=f"romm@{get_version()}",
        before_send=_redact_event,
        before_breadcrumb=_redact_breadcrumb,
    )
