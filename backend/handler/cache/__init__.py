from typing import Final

from handler.cache.base import Cache
from handler.cache.valkey import ValkeyCache
from handler.redis_handler import sync_cache

SEVEN_DAYS: Final = 60 * 60 * 24 * 7

gallery_cache: Final[Cache] = ValkeyCache(
    sync_cache, namespace="filter_values", ttl=SEVEN_DAYS
)
