from collections.abc import Callable, Sequence
from typing import Final

from redis import Redis
from redis.client import Pipeline
from redis.exceptions import WatchError

from handler.cache.base import CacheKey, IdPage, Version
from handler.redis_handler import as_text

ID_PUSH_CHUNK: Final = 10_000


class ValkeyCache:
    def __init__(self, client: Redis) -> None:
        self._client = client

    def get[T](self, key: CacheKey[T]) -> T | None:
        raw = self._client.get(key.key)
        return None if raw is None else key.decode(raw)

    def put[T](
        self,
        key: CacheKey[T],
        value: T,
        *,
        ttl: int,
        version: Version | None = None,
    ) -> None:
        payload = key.encode(value)

        def write(pipe: Pipeline) -> None:
            pipe.set(key.key, payload, ex=ttl)

        self._write(write, key.key, ttl, version)

    def get_ids(
        self, key: CacheKey[list[int]], offset: int = 0, limit: int | None = None
    ) -> IdPage | None:
        if offset == 0 and limit is None:
            window = self._client.lrange(key.key, 0, -1)
            total = len(window)
        else:
            end = -1 if limit is None else offset + limit - 1
            with self._client.pipeline(transaction=False) as pipe:
                pipe.lrange(key.key, offset, end)
                pipe.llen(key.key)
                window, total = pipe.execute()
        if not total:
            return None
        return IdPage([int(item) for item in window], int(total))

    def put_ids(
        self,
        key: CacheKey[list[int]],
        ids: Sequence[int],
        *,
        ttl: int,
        version: Version | None = None,
    ) -> None:
        if not ids:
            return

        def write(pipe: Pipeline) -> None:
            pipe.delete(key.key)
            for start in range(0, len(ids), ID_PUSH_CHUNK):
                pipe.rpush(key.key, *ids[start : start + ID_PUSH_CHUNK])
            pipe.expire(key.key, ttl)

        self._write(write, key.key, ttl, version)

    def _write(
        self,
        write: Callable[[Pipeline], None],
        key: str,
        ttl: int,
        version: Version | None,
    ) -> None:
        with self._client.pipeline() as pipe:
            if version is None:
                write(pipe)
                pipe.execute()
                return
            counter_key = f"{version.namespace}:ver"
            index_key = f"{version.namespace}:keys:v{version.value}"
            try:
                pipe.watch(counter_key)
                current = pipe.get(counter_key)
                if (as_text(current) if current else "0") != version.value:
                    pipe.unwatch()
                    return
                pipe.multi()
                write(pipe)
                pipe.sadd(index_key, key)
                pipe.expire(index_key, ttl)
                pipe.execute()
            except WatchError:
                pass
