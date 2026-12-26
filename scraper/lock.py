"""Optional, non-blocking leases for overlapping directive runs."""

import os
from contextlib import asynccontextmanager
from uuid import uuid4

from scraper.logger import log

# An expired lease may already have been taken by another worker.
_RELEASE = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('del', KEYS[1])
end
return 0
"""


@asynccontextmanager
async def directive_lock(name: str, ttl: int = 3600):
    url = os.environ.get("SCRAPIT_LOCK_REDIS_URL")
    if not url:
        yield True
        return

    if type(ttl) is not int or ttl <= 0:
        raise ValueError("max_expected_runtime must be a positive integer in seconds")

    try:
        from redis import asyncio as redis
    except ImportError as exc:
        raise ImportError("Directive locking requires pip install 'redis>=5'") from exc

    key = f"scrapit:lock:{name}"
    token = uuid4().hex
    async with redis.from_url(url, socket_connect_timeout=5, socket_timeout=5) as client:
        if not await client.set(key, token, nx=True, ex=ttl):
            log(f"Skipping '{name}': another run holds the directive lock", "warning")
            yield False
            return

        try:
            yield True
        finally:
            try:
                released = await client.eval(_RELEASE, 1, key, token)
                if not released:
                    log(f"Lock for '{name}' expired before the run finished", "warning")
            except redis.RedisError:
                log(f"Could not release lock for '{name}', waiting for expiry", "warning")
