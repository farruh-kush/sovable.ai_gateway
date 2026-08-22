"""Redis-backed quotas, spend snapshots, and response-cache coordination."""

from __future__ import annotations

import time
import uuid

import redis.asyncio as aioredis

from ai_routing_shared.utils import get_logger

logger = get_logger(__name__)

_RELEASE_LOCK_SCRIPT = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
  return redis.call('DEL', KEYS[1])
end
return 0
"""

_RATE_LIMIT_SCRIPT = """
local now = tonumber(ARGV[1])
local window = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local member = ARGV[4]
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now - window)
local count = redis.call('ZCARD', KEYS[1])
if count >= limit then
  redis.call('EXPIRE', KEYS[1], window)
  return 0
end
redis.call('ZADD', KEYS[1], now, member)
redis.call('EXPIRE', KEYS[1], window)
return 1
"""


class RedisClient:
    """Async Redis client with atomic sliding-window quotas and cache helpers."""

    def __init__(self, url: str) -> None:
        self._url = url
        self.client: aioredis.Redis | None = None

    async def connect(self) -> None:
        """Open and verify the connection pool."""

        self.client = aioredis.from_url(
            self._url,
            encoding="utf-8",
            decode_responses=True,
            max_connections=50,
        )
        await self.client.ping()
        logger.info("redis_connected")

    async def disconnect(self) -> None:
        """Close the connection pool during application shutdown."""

        if self.client is not None:
            await self.client.aclose()
            self.client = None

    def _require_client(self) -> aioredis.Redis:
        if self.client is None:
            raise RuntimeError("Redis client is not connected")
        return self.client

    async def ping(self) -> bool:
        """Return whether Redis responds to a health probe."""

        return bool(await self._require_client().ping())

    async def check_rate_limit(self, key: str, limit: int, window_seconds: int) -> bool:
        """Atomically allow at most ``limit`` requests in a sliding window."""

        if limit <= 0:
            return False
        now = time.time()
        result = await self._require_client().eval(
            _RATE_LIMIT_SCRIPT,
            1,
            key,
            now,
            window_seconds,
            limit,
            f"{now:.6f}:{uuid.uuid4().hex}",
        )
        allowed = bool(int(result))
        if not allowed:
            logger.warning(
                "rate_limit_exceeded",
                key=key,
                limit=limit,
                window_seconds=window_seconds,
            )
        return allowed

    async def acquire_cache_lock(self, cache_key: str, owner: str, ttl_seconds: int = 30) -> bool:
        """Acquire a short-lived cross-worker lock for one cache key."""

        result = await self._require_client().set(
            f"cache-lock:{cache_key}", owner, nx=True, ex=ttl_seconds
        )
        return bool(result)

    async def release_cache_lock(self, cache_key: str, owner: str) -> None:
        """Release a cache lock only when this request still owns it."""

        await self._require_client().eval(
            _RELEASE_LOCK_SCRIPT,
            1,
            f"cache-lock:{cache_key}",
            owner,
        )

    async def get_cached_response(self, cache_key: str) -> str | None:
        """Return a cached completion response, or ``None`` on a miss."""

        return await self._require_client().get(f"cache:{cache_key}")

    async def set_cached_response(self, cache_key: str, response: str, ttl_seconds: int = 3600) -> None:
        """Store a completion response with a bounded TTL."""

        await self._require_client().setex(f"cache:{cache_key}", ttl_seconds, response)

    async def get_monthly_spend(self, api_key_id: str) -> float:
        """Read the Billing Service monthly-spend snapshot from Redis."""

        value = await self._require_client().get(f"spend:{api_key_id}:monthly")
        return float(value) if value else 0.0
