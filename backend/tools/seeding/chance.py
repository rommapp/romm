import random
from datetime import datetime, timedelta


def rand_hex(rng: random.Random, nbytes: int) -> str:
    return "%0*x" % (nbytes * 2, rng.getrandbits(nbytes * 8))


def rand_past(rng: random.Random, now: datetime, max_days: int = 730) -> datetime:
    return now - timedelta(days=rng.randint(0, max_days), seconds=rng.randint(0, 86400))


class Ids:
    """Hands out monotonically increasing integer primary keys per table."""

    def __init__(self, start: dict[str, int]) -> None:
        self._next = dict(start)

    def take(self, table: str, count: int = 1) -> int:
        first = self._next[table]
        self._next[table] = first + count
        return first
