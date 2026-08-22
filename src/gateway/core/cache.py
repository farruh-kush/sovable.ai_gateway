"""Process-local cache coordination for Gateway workers."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any


@asynccontextmanager
async def cache_lock(app: Any, cache_key: str) -> AsyncIterator[None]:
    """Serialize identical requests inside one worker without global locks."""

    locks: dict[str, asyncio.Lock] = getattr(app.state, "cache_locks", {})
    lock = locks.setdefault(cache_key, asyncio.Lock())
    async with lock:
        yield
    if len(locks) > 2048:
        for key, candidate in list(locks.items()):
            if key != cache_key and not candidate.locked():
                locks.pop(key, None)
                if len(locks) <= 1024:
                    break
