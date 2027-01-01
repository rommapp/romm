import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol, cast


@dataclass(frozen=True)
class CacheKey[ValueT]:
    key: str

    def encode(self, value: ValueT) -> str:
        return json.dumps(value)

    def decode(self, raw: bytes | str) -> ValueT:
        return cast(ValueT, json.loads(raw))


@dataclass(frozen=True)
class IdPage:
    ids: list[int]
    total: int


class Snapshot(Protocol):
    def get[T](self, key: CacheKey[T]) -> T | None: ...

    def put[T](self, key: CacheKey[T], value: T) -> None: ...

    def get_ids(
        self, key: CacheKey[list[int]], offset: int = 0, limit: int | None = None
    ) -> IdPage | None: ...

    def put_ids(self, key: CacheKey[list[int]], ids: Sequence[int]) -> None: ...


class Cache(Protocol):
    def open(self) -> Snapshot: ...

    def clear(self) -> None: ...
