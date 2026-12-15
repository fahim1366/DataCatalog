from __future__ import annotations

import logging
import uuid
from contextlib import asynccontextmanager, contextmanager
from typing import Any, AsyncIterator, Iterator, Optional

from fastapi import HTTPException, status
from redis.exceptions import RedisError

logger = logging.getLogger(__name__)

_RELEASE_LUA = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("del", KEYS[1])
else
    return 0
end
""".strip()


@asynccontextmanager
async def acquire_redis_lock(
    redis_client: Any,
    key: str,
    ttl_seconds: int = 300,
) -> AsyncIterator[Optional[str]]:
    """
    Async distributed lock using Redis SET NX EX and atomic Lua token-checked release.
    Yields the lock token string if acquired, or None if already held.
    Fails closed with HTTP 503 if Redis is unreachable.
    """
    if redis_client is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="سرویس قفل توزیع‌شده (Redis) در دسترس نیست.",
        )

    token = uuid.uuid4().hex
    try:
        acquired = await redis_client.set(key, token, nx=True, ex=ttl_seconds)
    except (RedisError, OSError) as exc:
        logger.error("Redis distributed lock acquisition failed for key=%s: %s", key, exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="سرویس قفل توزیع‌شده (Redis) در دسترس نیست.",
        ) from exc

    if not acquired:
        yield None
        return

    try:
        yield token
    finally:
        try:
            await redis_client.eval(_RELEASE_LUA, 1, key, token)
        except (RedisError, OSError) as exc:
            logger.warning("Redis distributed lock release failed for key=%s: %s", key, exc)


@contextmanager
def acquire_sync_redis_lock(
    redis_client: Any,
    key: str,
    ttl_seconds: int = 600,
) -> Iterator[Optional[str]]:
    """
    Synchronous distributed lock for Celery workers using Redis SET NX EX and atomic Lua release.
    Yields the lock token string if acquired, or None if already held.
    Fails closed with HTTP 503 if Redis is unreachable.
    """
    if redis_client is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="سرویس قفل توزیع‌شده (Redis) در دسترس نیست.",
        )

    token = uuid.uuid4().hex
    try:
        acquired = redis_client.set(key, token, nx=True, ex=ttl_seconds)
    except (RedisError, OSError) as exc:
        logger.error("Sync Redis distributed lock acquisition failed for key=%s: %s", key, exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="سرویس قفل توزیع‌شده (Redis) در دسترس نیست.",
        ) from exc

    if not acquired:
        yield None
        return

    try:
        yield token
    finally:
        try:
            redis_client.eval(_RELEASE_LUA, 1, key, token)
        except (RedisError, OSError) as exc:
            logger.warning("Sync Redis distributed lock release failed for key=%s: %s", key, exc)
