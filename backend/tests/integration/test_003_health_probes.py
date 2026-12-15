from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from backend.src.main import app


@pytest.mark.asyncio
async def test_health_live_always_returns_200_even_when_db_and_redis_down() -> None:
    broken_engine = MagicMock()
    broken_engine.connect.side_effect = RuntimeError("DB down")
    with patch("backend.src.main.engine", broken_engine):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get("/health/live")
            assert resp.status_code == 200
            assert resp.json() == {"status": "alive"}


@pytest.mark.asyncio
async def test_health_ready_returns_200_when_healthy_and_503_when_degraded() -> None:
    mock_redis_ok = MagicMock()
    mock_redis_ok.ping = AsyncMock(return_value=True)
    mock_redis_ok.aclose = AsyncMock(return_value=None)

    with patch("redis.asyncio.from_url", return_value=mock_redis_ok):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp_ok = await client.get("/health/ready")
            assert resp_ok.status_code == 200
            body_ok = resp_ok.json()
            assert body_ok["status"] == "ready"
            assert body_ok["checks"] == {"database": "up", "redis": "up"}

    mock_redis_down = MagicMock()
    mock_redis_down.ping = AsyncMock(side_effect=ConnectionError("Redis down"))
    mock_redis_down.aclose = AsyncMock(return_value=None)

    with patch("redis.asyncio.from_url", return_value=mock_redis_down):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp_down = await client.get("/health/ready")
            assert resp_down.status_code == 503
            body_down = resp_down.json()
            assert body_down["status"] == "not_ready"
            assert body_down["checks"]["redis"] == "down"
