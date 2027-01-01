from collections.abc import Sequence

from handler.cache.base import CacheKey, IdPage, Version


class NeverHitCache:
    def get[T](self, key: CacheKey[T]) -> T | None:
        return None

    def put[T](
        self,
        key: CacheKey[T],
        value: T,
        *,
        ttl: int,
        version: Version | None = None,
    ) -> None:
        pass

    def get_ids(
        self, key: CacheKey[list[int]], offset: int = 0, limit: int | None = None
    ) -> IdPage | None:
        return None

    def put_ids(
        self,
        key: CacheKey[list[int]],
        ids: Sequence[int],
        *,
        ttl: int,
        version: Version | None = None,
    ) -> None:
        pass
