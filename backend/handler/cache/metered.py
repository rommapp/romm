from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from threading import Lock
from time import perf_counter
from typing import Literal

from handler.cache.base import Cache, CacheKey, IdPage, Version
from logger.logger import log

Timer = Literal["read_ms", "write_ms"]


class Counter(StrEnum):
    HIT = "hits"
    MISS = "misses"
    ERROR = "errors"
    WRITE = "writes"


@dataclass
class CacheStats:
    hits: int = 0
    misses: int = 0
    errors: int = 0
    writes: int = 0
    read_ms: float = 0.0
    write_ms: float = 0.0


class MeteredCache:
    def __init__(self, backend: Cache, *, name: str) -> None:
        self.name = name
        self._backend = backend
        self._stats = CacheStats()
        self._lock = Lock()

    @property
    def stats(self) -> CacheStats:
        with self._lock:
            return replace(self._stats)

    def get[T](self, key: CacheKey[T]) -> T | None:
        return self._read(lambda: self._backend.get(key))

    def put[T](
        self,
        key: CacheKey[T],
        value: T,
        *,
        ttl: int,
        version: Version | None = None,
    ) -> None:
        self._write(lambda: self._backend.put(key, value, ttl=ttl, version=version))

    def get_ids(
        self, key: CacheKey[list[int]], offset: int = 0, limit: int | None = None
    ) -> IdPage | None:
        return self._read(lambda: self._backend.get_ids(key, offset, limit))

    def put_ids(
        self,
        key: CacheKey[list[int]],
        ids: Sequence[int],
        *,
        ttl: int,
        version: Version | None = None,
    ) -> None:
        self._write(lambda: self._backend.put_ids(key, ids, ttl=ttl, version=version))

    def _read[T](self, read: Callable[[], T]) -> T:
        started = perf_counter()
        try:
            result = read()
        except Exception:
            self._record(Counter.ERROR, "read_ms", started)
            raise
        self._record(
            Counter.MISS if result is None else Counter.HIT, "read_ms", started
        )
        return result

    def _write(self, write: Callable[[], None]) -> None:
        started = perf_counter()
        try:
            write()
        except Exception:
            self._record(Counter.ERROR, "write_ms", started)
            raise
        self._record(Counter.WRITE, "write_ms", started)

    def _record(self, counter: Counter, timer: Timer, started: float) -> None:
        elapsed = (perf_counter() - started) * 1000
        with self._lock:
            setattr(self._stats, counter, getattr(self._stats, counter) + 1)
            setattr(self._stats, timer, getattr(self._stats, timer) + elapsed)
        log.debug(f"cache {self.name}: {counter} {elapsed:.2f} ms")
