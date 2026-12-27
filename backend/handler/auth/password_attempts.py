"""A cap on wrong passwords, counted per account and address."""

import hashlib
import hmac
import unicodedata
from dataclasses import dataclass
from typing import Final

from fastapi import HTTPException, status
from redis.client import Pipeline

from config import ROMM_AUTH_SECRET_KEY
from handler.redis_handler import as_text, sync_cache
from logger.logger import log

# Different wrong passwords one address may try for one account each window.
PASSWORD_ATTEMPT_LIMIT: Final = 10
PASSWORD_ATTEMPT_WINDOW_SECONDS: Final = 5 * 60
_KEY_PREFIX: Final = "romm:password-attempts:digests"
_CHECKING: Final = "checking"
_WRONG: Final = "wrong"


class TooManyPasswordAttemptsException(HTTPException):
    def __init__(self) -> None:
        super().__init__(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many wrong passwords. Try again in a few minutes.",
        )


def keyed_digest(text: str) -> str:
    """A hash only this server can compute, so guesses can't be checked against it."""
    return hmac.new(
        ROMM_AUTH_SECRET_KEY.encode(), text.encode(), hashlib.sha256
    ).hexdigest()


def password_digest(password: str) -> str:
    """A digest that tells a repeated password from a new one, too short to recover it from."""
    return keyed_digest(password)[:8]


def fold_username(username: str) -> str:
    """The form under which spellings of one name share their attempts."""
    # MariaDB and MySQL also find an account under accented spellings of its
    # name and with spaces after it.
    decomposed = unicodedata.normalize("NFKD", username)
    bare = "".join(c for c in decomposed if not unicodedata.combining(c))
    return bare.casefold().rstrip(" ")


@dataclass(frozen=True, slots=True)
class PasswordAttempts:
    """The wrong passwords an address tried for an account in the current window.

    A Redis hash of password digests, each `_CHECKING` or `_WRONG`.
    """

    username: str
    address: str | None

    @property
    def _key(self) -> str:
        # Hashed to a fixed size, since both parts can come from the caller.
        name = hashlib.sha256(fold_username(self.username).encode()).hexdigest()
        return f"{_KEY_PREFIX}:{name}:{self.address}"

    def reserve(self, password: str) -> None:
        """Count a password before it is checked, so parallel guesses share one limit.

        Raises:
            TooManyPasswordAttemptsException: The window's attempts are used up.
        """
        digest = password_digest(password)

        def count(pipe: Pipeline) -> None:
            tried = {
                as_text(field): as_text(state)
                for field, state in pipe.hgetall(self._key).items()
            }
            pipe.multi()
            # A client signing in with several requests at once is one attempt.
            if tried.get(digest) == _CHECKING:
                return
            if len(tried) >= PASSWORD_ATTEMPT_LIMIT:
                raise TooManyPasswordAttemptsException
            # A client that keeps sending an outdated password must not use up the
            # attempts of the person signing in from the same address.
            if digest not in tried:
                self._write(pipe, digest, _CHECKING)

        try:
            sync_cache.transaction(count, self._key)
        except TooManyPasswordAttemptsException:
            raise
        except Exception:  # noqa: BLE001 - an outage must not refuse every sign-in
            log.exception("Failed to count a password attempt")

    def settle(self, password: str, *, correct: bool) -> None:
        """Keep a reserved password's attempt when it was wrong, or give it back."""
        digest = password_digest(password)
        try:
            pipe = sync_cache.pipeline()
            if correct:
                pipe.hdel(self._key, digest)
            else:
                self._write(pipe, digest, _WRONG)
            pipe.execute()
        except Exception:  # noqa: BLE001 - an outage must not refuse every sign-in
            log.exception("Failed to settle a password attempt")

    def _write(self, pipe: Pipeline, digest: str, state: str) -> None:
        pipe.hset(self._key, digest, state)
        # Only the write that starts a window sets its TTL.
        pipe.expire(self._key, PASSWORD_ATTEMPT_WINDOW_SECONDS, nx=True)
