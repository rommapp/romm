from typing import TYPE_CHECKING, Any

from config import SENTRY_DSN
from logger.formatter import redact_sensitive
from utils import get_version

if TYPE_CHECKING:
    from sentry_sdk.types import Breadcrumb, BreadcrumbHint, Event, Hint


def _redact(value: Any) -> Any:
    """Mask sensitive values in every string of a Sentry payload."""
    if isinstance(value, str):
        return redact_sensitive(value)
    if isinstance(value, dict):
        return {key: _redact(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_redact(item) for item in value]
    return value


def _redact_event(event: "Event", hint: "Hint") -> "Event":
    """Mask provider credentials an exception message or stack local can carry in a URL."""
    redacted: Event = _redact(event)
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
