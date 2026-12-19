"""Link one streaming exit's state and saves archive, from whichever pull files second."""

import asyncio
from typing import Literal, NamedTuple

from handler.database import db_state_handler
from handler.redis_handler import async_cache
from logger.logger import log
from models.assets import Save, State

_KEY_PREFIX = "romm:streaming:exit-pair:"
# Outlives the slowest exit save pull, whose job times out at 10 minutes.
_TTL_SECONDS = 15 * 60

_Side = Literal["state", "save"]


class _Filed(NamedTuple):
    id: int
    content_hash: str | None

    def encode(self) -> str:
        return f"{self.id}:{self.content_hash or ''}"

    @classmethod
    def decode(cls, raw: bytes | str) -> "_Filed":
        text = raw.decode() if isinstance(raw, bytes) else raw
        row_id, _, content_hash = text.partition(":")
        return cls(int(row_id), content_hash or None)


async def _meet(broker_session_id: str, side: _Side, own: _Filed) -> _Filed | None:
    """Leave `own` for the other pull and return what it filed, if it already did."""
    key = f"{_KEY_PREFIX}{broker_session_id}"
    other: _Side = "save" if side == "state" else "state"
    # One transaction, so of two pulls landing together at least one sees the other.
    async with async_cache.pipeline(transaction=True) as pipe:
        pipe.hset(key, side, own.encode())
        pipe.hget(key, other)
        pipe.expire(key, _TTL_SECONDS)
        _set, theirs, _expire = await pipe.execute()
    return _Filed.decode(theirs) if theirs else None


async def _pair(broker_session_id: str | None, side: _Side, own: _Filed) -> None:
    if not broker_session_id:
        return
    # Best-effort: an unpaired state resumes with the newest archive.
    try:
        other = await _meet(broker_session_id, side, own)
        if other is None:
            return
        state, save = (own, other) if side == "state" else (other, own)
        # Skipped when either file changed after it was filed.
        await asyncio.to_thread(
            db_state_handler.pair_with_save,
            state.id,
            state.content_hash,
            save.id,
            save.content_hash,
        )
    except Exception:
        # Either row may have been pruned or deleted since it was filed.
        log.exception("could not pair the exit's state and archive")


async def state_filed(broker_session_id: str | None, state: State) -> None:
    """Record the state an exit filed, linking it to that exit's archive if already filed."""
    await _pair(broker_session_id, "state", _Filed(state.id, state.content_hash))


async def save_filed(broker_session_id: str | None, save: Save) -> None:
    """Record the archive an exit filed, linking it to that exit's state if already filed."""
    await _pair(broker_session_id, "save", _Filed(save.id, save.content_hash))
