from array import array
from collections.abc import Callable, Sequence
from typing import Final, cast

from redis import Redis
from redis.client import Pipeline
from redis.exceptions import WatchError

from handler.cache.base import CacheKey, IdPage
from handler.redis_handler import as_text

ID_TYPE: Final = "I"
ID_BYTES: Final = array(ID_TYPE).itemsize


def _pack_ids(ids: Sequence[int]) -> bytes:
    return array(ID_TYPE, ids).tobytes()


def _unpack_ids(packed: bytes) -> list[int]:
    ids = array(ID_TYPE)
    ids.frombytes(packed)
    return ids.tolist()


def _counter_key(namespace: str) -> str:
    return f"{namespace}:ver"


def _index_key(namespace: str, version: str) -> str:
    return f"{namespace}:keys:v{version}"


def _counter_value(raw: bytes | str | None) -> str:
    return "0" if raw is None else as_text(raw)


class ValkeySnapshot:
    def __init__(
        self, client: Redis, *, namespace: str, version: str, ttl: int
    ) -> None:
        self._client = client
        self._namespace = namespace
        self._version = version
        self._ttl = ttl

    def get[T](self, key: CacheKey[T]) -> T | None:
        raw = self._client.get(self._stored_key(key))
        return None if raw is None else key.decode(raw)

    def put[T](self, key: CacheKey[T], value: T) -> None:
        stored_key = self._stored_key(key)
        payload = key.encode(value)

        def write(pipe: Pipeline) -> None:
            pipe.set(stored_key, payload, ex=self._ttl)

        self._write_unless_cleared(stored_key, write)

    def get_ids(
        self, key: CacheKey[list[int]], offset: int = 0, limit: int | None = None
    ) -> IdPage | None:
        stored_key = self._packed_key(key)
        if offset == 0 and limit is None:
            packed = cast(bytes | None, self._client.get(stored_key))
            if packed is None:
                return None
            ids = _unpack_ids(packed)
            return IdPage(ids, len(ids))

        end = -1 if limit is None else (offset + limit) * ID_BYTES - 1
        with self._client.pipeline(transaction=False) as pipe:
            pipe.getrange(stored_key, offset * ID_BYTES, end)
            pipe.strlen(stored_key)
            window, size = pipe.execute()
        if not size:
            return None
        return IdPage(_unpack_ids(window), size // ID_BYTES)

    def put_ids(self, key: CacheKey[list[int]], ids: Sequence[int]) -> None:
        if not ids:
            return
        stored_key = self._packed_key(key)
        packed = _pack_ids(ids)

        def write(pipe: Pipeline) -> None:
            pipe.set(stored_key, packed, ex=self._ttl)

        self._write_unless_cleared(stored_key, write)

    def _stored_key[T](self, key: CacheKey[T]) -> str:
        return f"{self._namespace}:v{self._version}:{key.key}"

    def _packed_key(self, key: CacheKey[list[int]]) -> str:
        return f"{self._stored_key(key)}:packed"

    def _write_unless_cleared(
        self, stored_key: str, write: Callable[[Pipeline], None]
    ) -> None:
        counter_key = _counter_key(self._namespace)
        index_key = _index_key(self._namespace, self._version)
        with self._client.pipeline() as pipe:
            try:
                pipe.watch(counter_key)
                if _counter_value(pipe.get(counter_key)) != self._version:
                    pipe.unwatch()
                    return
                pipe.multi()
                write(pipe)
                pipe.sadd(index_key, stored_key)
                pipe.expire(index_key, self._ttl)
                pipe.execute()
            except WatchError:
                pass


class ValkeyCache:
    def __init__(self, client: Redis, *, namespace: str, ttl: int) -> None:
        self._client = client
        self._namespace = namespace
        self._ttl = ttl

    def open(self) -> ValkeySnapshot:
        version = _counter_value(self._client.get(_counter_key(self._namespace)))
        return ValkeySnapshot(
            self._client, namespace=self._namespace, version=version, ttl=self._ttl
        )

    def clear(self) -> None:
        cleared = int(self._client.incr(_counter_key(self._namespace))) - 1
        index_key = _index_key(self._namespace, str(cleared))
        stored_keys = [as_text(member) for member in self._client.smembers(index_key)]
        self._client.delete(*stored_keys, index_key)
