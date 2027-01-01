import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from handler.cache.base import CacheKey, IdPage
from handler.cache.metered import MeteredCache
from handler.cache.never_hit import NeverHitCache
from handler.cache.valkey import ValkeyCache
from handler.redis_handler import sync_cache

TTL = 60
VALUE = CacheKey[int]("t:value")
IDS = CacheKey[list[int]]("t:ids")


@pytest.fixture(autouse=True)
def _flush_cache():
    sync_cache.flushall()
    yield
    sync_cache.flushall()


@pytest.fixture
def cache() -> MeteredCache:
    return MeteredCache(ValkeyCache(sync_cache), name="test")


def test_counts_hits_misses_and_writes(cache: MeteredCache):
    assert cache.get(VALUE) is None
    assert cache.get_ids(IDS) is None

    cache.put(VALUE, 1, ttl=TTL)
    cache.put_ids(IDS, [7], ttl=TTL)

    assert cache.get(VALUE) == 1
    assert cache.get_ids(IDS, 0, 1) == IdPage([7], 1)

    assert (cache.stats.hits, cache.stats.misses, cache.stats.writes) == (2, 2, 2)
    assert cache.stats.read_ms > 0
    assert cache.stats.write_ms > 0


def test_never_hit_backend_counts_only_misses():
    cache = MeteredCache(NeverHitCache(), name="test")

    cache.put(VALUE, 1, ttl=TTL)
    cache.get(VALUE)

    assert (cache.stats.hits, cache.stats.misses, cache.stats.writes) == (0, 1, 1)


def test_counts_and_reraises_errors(
    cache: MeteredCache, monkeypatch: pytest.MonkeyPatch
):
    def fail(*args: object, **kwargs: object) -> None:
        raise RedisConnectionError("down")

    monkeypatch.setattr(sync_cache, "get", fail)

    with pytest.raises(RedisConnectionError):
        cache.get(VALUE)

    assert (cache.stats.errors, cache.stats.hits, cache.stats.misses) == (1, 0, 0)
