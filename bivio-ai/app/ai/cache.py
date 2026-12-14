"""Response cache for LLM results. Redis when REDIS_URL is set (shared across
processes and restarts), otherwise a small in-process TTL cache."""
from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict

log = logging.getLogger(__name__)


class _MemoryCache:
    def __init__(self, max_items: int = 5000) -> None:
        self._data: OrderedDict[str, tuple[float, str]] = OrderedDict()
        self._max = max_items
        self._lock = threading.Lock()

    def get(self, key: str) -> str | None:
        with self._lock:
            item = self._data.get(key)
            if not item:
                return None
            expires, value = item
            if expires < time.time():
                self._data.pop(key, None)
                return None
            self._data.move_to_end(key)
            return value

    def set(self, key: str, value: str, ttl: int) -> None:
        with self._lock:
            self._data[key] = (time.time() + ttl, value)
            self._data.move_to_end(key)
            while len(self._data) > self._max:
                self._data.popitem(last=False)


class _RedisCache:
    def __init__(self, url: str) -> None:
        import redis

        self._r = redis.Redis.from_url(url, socket_timeout=2, socket_connect_timeout=2, decode_responses=True)

    def get(self, key: str) -> str | None:
        try:
            return self._r.get(key)
        except Exception as exc:  # cache is an optimisation; never fail the request
            log.warning("redis get failed: %s", exc)
            return None

    def set(self, key: str, value: str, ttl: int) -> None:
        try:
            self._r.set(key, value, ex=ttl)
        except Exception as exc:
            log.warning("redis set failed: %s", exc)


_cache: _MemoryCache | _RedisCache | None = None


def get_cache() -> _MemoryCache | _RedisCache:
    global _cache
    if _cache is None:
        from app.config import get_settings

        url = get_settings().redis_url
        _cache = _RedisCache(url) if url else _MemoryCache()
    return _cache
