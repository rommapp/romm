from collections.abc import Sequence

from handler.cache.base import CacheKey, IdPage


class NeverHitSnapshot:
    def get[T](self, key: CacheKey[T]) -> T | None:
        return None

    def put[T](self, key: CacheKey[T], value: T) -> None:
        pass

    def get_ids(
        self, key: CacheKey[list[int]], offset: int = 0, limit: int | None = None
    ) -> IdPage | None:
        return None

    def put_ids(self, key: CacheKey[list[int]], ids: Sequence[int]) -> None:
        pass


class NeverHitCache:
    def open(self) -> NeverHitSnapshot:
        return NeverHitSnapshot()

    def clear(self) -> None:
        pass
