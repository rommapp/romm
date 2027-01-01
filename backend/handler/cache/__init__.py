from typing import Final

from handler.cache.metered import MeteredCache
from handler.cache.valkey import ValkeyCache
from handler.redis_handler import sync_cache

gallery_cache: Final = MeteredCache(ValkeyCache(sync_cache), name="gallery")
