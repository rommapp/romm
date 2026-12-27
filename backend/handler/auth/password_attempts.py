"""A cap on wrong passwords, counted per account and address."""

import hashlib
import hmac
import unicodedata
from dataclasses import dataclass
from typing import Final

from fastapi import HTTPException, status

from config import ROMM_AUTH_SECRET_KEY
from handler.redis_handler import sync_cache
from logger.logger import log
from utils.rate_limit import count_in_window

# Different wrong passwords one address may try for one account each window.
PASSWORD_ATTEMPT_LIMIT: Final = 10
PASSWORD_ATTEMPT_WINDOW_SECONDS: Final = 5 * 60
_KEY_PREFIX: Final = "romm:password-attempts"


class TooManyPasswordAttemptsException(HTTPException):
    def __init__(self) -> None:
        super().__init__(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many wrong passwords. Try again in a few minutes.",
        )


def password_digest(password: str) -> str:
    """Tells repeats of one password apart from new ones, too short to recover it from."""
    return hmac.new(
        ROMM_AUTH_SECRET_KEY.encode(), password.encode(), hashlib.sha256
    ).hexdigest()[:8]


def fold_username(username: str) -> str:
    """The form under which spellings of one name share their attempts."""
    # MariaDB and MySQL also find an account under accented spellings of its
    # name and with spaces after it.
    decomposed = unicodedata.normalize("NFKD", username)
    bare = "".join(c for c in decomposed if not unicodedata.combining(c))
    return bare.casefold().rstrip(" ")


@dataclass(frozen=True, slots=True)
class PasswordAttempts:
    """The wrong passwords an address tried for an account in the current window."""

    username: str
    address: str | None

    @property
    def _key(self) -> str:
        # Hashed to a fixed size, since both parts can come from the caller.
        name = hashlib.sha256(fold_username(self.username).encode()).hexdigest()
        return f"{_KEY_PREFIX}:{name}:{self.address}"

    def refuse_when_spent(self) -> None:
        """Raise a 429 once the window's attempts are used up."""
        try:
            count = int(sync_cache.get(self._key) or 0)
        except Exception:  # noqa: BLE001 - an outage must not refuse every sign-in
            log.exception("Failed to read the password attempts")
            return
        if count >= PASSWORD_ATTEMPT_LIMIT:
            raise TooManyPasswordAttemptsException

    def add(self, password: str) -> None:
        """Count a wrong password, once per window however often it is repeated."""
        # A client that keeps sending an outdated password must not use up the
        # attempts of the person signing in from the same address.
        repeat_key = f"{self._key}:{password_digest(password)}"
        try:
            if sync_cache.set(
                repeat_key, 1, nx=True, ex=PASSWORD_ATTEMPT_WINDOW_SECONDS
            ):
                count_in_window(self._key, PASSWORD_ATTEMPT_WINDOW_SECONDS)
        except Exception:  # noqa: BLE001 - an outage must not refuse every sign-in
            log.exception("Failed to count a password attempt")
