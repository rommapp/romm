"""Link the state and the saves archive one streaming exit files.

The exit files them from two separate pulls that finish in either order, so
each pull leaves its id under the broker session and the second one links them.
"""

import asyncio
from typing import Literal

from handler.database import db_state_handler
from handler.redis_handler import async_cache
from logger.logger import log

_KEY_PREFIX = "romm:streaming:exit-pair:"
# Outlives the slowest exit save pull, whose job times out at 10 minutes.
_TTL_SECONDS = 15 * 60

_Side = Literal["state", "save"]


async def _meet(broker_session_id: str, side: _Side, own_id: int) -> int | None:
    """Leave `own_id` for the other pull and return its id, if it already filed."""
    key = f"{_KEY_PREFIX}{broker_session_id}"
    other: _Side = "save" if side == "state" else "state"
    # One transaction, so of two pulls landing together at least one sees the other.
    async with async_cache.pipeline(transaction=True) as pipe:
        pipe.hset(key, side, own_id)
        pipe.hget(key, other)
        pipe.expire(key, _TTL_SECONDS)
        _set, theirs, _expire = await pipe.execute()
    return int(theirs) if theirs else None


async def _pair(broker_session_id: str | None, side: _Side, own_id: int) -> None:
    if not broker_session_id:
        return
    # Best-effort: an unpaired state resumes with the newest archive.
    try:
        other_id = await _meet(broker_session_id, side, own_id)
        if other_id is None:
            return
        state_id, save_id = (
            (own_id, other_id) if side == "state" else (other_id, own_id)
        )
        # Keeps updated_at, as the state's bytes are unchanged.
        await asyncio.to_thread(
            db_state_handler.update_state, state_id, {"save_id": save_id}, touch=False
        )
    except Exception:
        # Either row may have been pruned or deleted since it filed.
        log.exception("could not pair the exit's state and archive")


async def state_filed(broker_session_id: str | None, state_id: int) -> None:
    """Record the state an exit filed, linking it to that exit's archive if it is in."""
    await _pair(broker_session_id, "state", state_id)


async def save_filed(broker_session_id: str | None, save_id: int) -> None:
    """Record the archive an exit filed, linking it to that exit's state if it is in."""
    await _pair(broker_session_id, "save", save_id)
