from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from typing import AsyncGenerator
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

from backend.src.api.v1 import api_v1_router
from backend.src.core.config import settings
from backend.src.core.database import (
    check_database_health,
    dispose_engine,
    engine,
)

logger = logging.getLogger(__name__)


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Enforces standard HTTP security hardening headers across all REST API responses."""

    async def dispatch(self, request: Request, call_next):
        response: Response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        return response


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Application lifespan context manager for graceful shutdown."""
    yield
    await dispose_engine()


app = FastAPI(
    title=settings.PROJECT_NAME,
    version=settings.VERSION,
    description="Enterprise Data Catalog REST API",
    lifespan=lifespan,
)

# CORS middleware for enterprise Angular frontend (strictly allowing port 4200 & localhost dev server)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:4200",
        "http://127.0.0.1:4200",
        "http://localhost:8000",
        "http://127.0.0.1:8000",
    ],
    allow_origin_regex=r"http://(localhost|127\.0\.0\.1)(:\d+)?",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Security headers middleware
app.add_middleware(SecurityHeadersMiddleware)

# Wire API routes
app.include_router(api_v1_router, prefix=settings.API_V1_STR)


@app.get("/health", tags=["Health"])
async def health_check():
    """Health check endpoint checking database connectivity."""
    db_health = await check_database_health()
    return {
        "status": "UP",
        "database": db_health,
    }


@app.get("/health/live", tags=["Health"])
async def health_live():
    """Kubernetes liveness probe: returns immediately with zero external checks."""
    return {"status": "alive"}


@app.get("/health/ready", tags=["Health"])
async def health_ready():
    """Kubernetes readiness probe: verifies PostgreSQL (SELECT 1) and Redis (PING) within 2s timeouts."""
    import redis.asyncio as aioredis

    db_status = "down"
    redis_status = "down"

    async def _check_db() -> None:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))

    try:
        await asyncio.wait_for(_check_db(), timeout=2.0)
        db_status = "up"
    except Exception as exc:
        logger.warning("Readiness DB check failed: %s", exc)

    redis_client = None
    try:
        redis_client = aioredis.from_url(settings.REDIS_URL, decode_responses=True)
        await asyncio.wait_for(redis_client.ping(), timeout=2.0)
        redis_status = "up"
    except Exception as exc:
        logger.warning("Readiness Redis check failed: %s", exc)
    finally:
        if redis_client is not None:
            try:
                await redis_client.aclose()
            except Exception:
                pass

    if db_status == "up" and redis_status == "up":
        return {"status": "ready", "checks": {"database": db_status, "redis": redis_status}}

    return JSONResponse(
        status_code=503,
        content={"status": "not_ready", "checks": {"database": db_status, "redis": redis_status}},
    )
