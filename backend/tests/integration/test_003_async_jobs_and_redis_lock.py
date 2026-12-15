from __future__ import annotations

import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional
from unittest.mock import MagicMock, patch

import openpyxl
import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.src.api.dependencies.rbac import UserContext, get_current_user
from backend.src.core.database import get_db_session
from backend.src.core.redis_lock import acquire_redis_lock, acquire_sync_redis_lock
from backend.src.main import app
from backend.src.models.async_jobs import AsyncJob, AsyncJobStatus, AsyncJobType
from backend.src.models.catalog import CatalogTable, DatabaseSchema, TableType
from backend.src.models.connections import DatabaseConnection, DatabaseEngine
from backend.src.models.identity import User, UserStatus
from backend.src.models.rbac import PermissionAction, PermissionEffect, PermissionRule, ResourceType
from backend.src.services.reporting.report_service import report_service


class _InMemoryAsyncRedis:
    """Minimal async Redis test double supporting SET NX EX and Lua GET+DEL."""

    def __init__(self) -> None:
        self._store: dict[str, tuple[str, float]] = {}

    def _purge_if_expired(self, key: str) -> None:
        entry = self._store.get(key)
        if entry is not None and time.monotonic() >= entry[1]:
            del self._store[key]

    async def set(self, key: str, value: str, nx: bool = False, ex: Optional[int] = None) -> bool:
        self._purge_if_expired(key)
        if nx and key in self._store:
            return False
        expires_at = time.monotonic() + (ex if ex is not None else 3600)
        self._store[key] = (value, expires_at)
        return True

    async def get(self, key: str) -> Optional[str]:
        self._purge_if_expired(key)
        entry = self._store.get(key)
        return entry[0] if entry is not None else None

    async def eval(self, script: str, numkeys: int, key: str, token: str) -> int:
        assert numkeys == 1
        assert "redis.call" in script
        self._purge_if_expired(key)
        entry = self._store.get(key)
        if entry is not None and entry[0] == token:
            del self._store[key]
            return 1
        return 0


class _BrokenAsyncRedis:
    async def set(self, *args: Any, **kwargs: Any) -> bool:
        raise RedisError("Connection refused")

    async def eval(self, *args: Any, **kwargs: Any) -> int:
        raise RedisError("Connection refused")


class _BrokenSyncRedis:
    def set(self, *args: Any, **kwargs: Any) -> bool:
        raise RedisError("Connection refused")

    def eval(self, *args: Any, **kwargs: Any) -> int:
        raise RedisError("Connection refused")


@pytest.mark.asyncio
async def test_acquire_redis_lock_exclusivity_and_lua_release() -> None:
    redis = _InMemoryAsyncRedis()

    async with acquire_redis_lock(redis, "lock:sync_recovery:job1", 300) as token1:
        assert token1 is not None
        # Concurrent acquisition fails (yields None)
        async with acquire_redis_lock(redis, "lock:sync_recovery:job1", 300) as token2:
            assert token2 is None

    # Released cleanly after exiting context manager -> can re-acquire
    async with acquire_redis_lock(redis, "lock:sync_recovery:job1", 300) as token3:
        assert token3 is not None


@pytest.mark.asyncio
async def test_acquire_redis_lock_expired_ttl_and_safe_lua_release() -> None:
    redis = _InMemoryAsyncRedis()

    async with acquire_redis_lock(redis, "lock:sync_recovery:job2", 1) as token1:
        assert token1 is not None
        # Simulate TTL expiration + another worker acquiring the lock
        redis._store["lock:sync_recovery:job2"] = ("other-worker-token", time.monotonic() + 300)

    # Exiting token1's context manager MUST NOT delete other-worker-token
    assert await redis.get("lock:sync_recovery:job2") == "other-worker-token"


@pytest.mark.asyncio
async def test_acquire_redis_lock_fail_closed_503_on_redis_outage() -> None:
    broken_async = _BrokenAsyncRedis()
    with pytest.raises(HTTPException) as exc_info:
        async with acquire_redis_lock(broken_async, "lock:sync_recovery:job3", 300):
            pass
    assert exc_info.value.status_code == 503


def test_acquire_sync_redis_lock_fail_closed_503_on_redis_outage() -> None:
    broken_sync = _BrokenSyncRedis()
    with pytest.raises(HTTPException) as exc_info:
        with acquire_sync_redis_lock(broken_sync, "lock:ai_desc:t1", 600):
            pass
    assert exc_info.value.status_code == 503


@pytest.mark.asyncio
async def test_no_process_local_locks_or_asyncio_create_task_and_503_when_celery_offline(
    test_db_session: AsyncSession,
) -> None:
    api_v1_dir = Path(__file__).resolve().parents[2] / "src" / "api" / "v1"
    connections_src = (api_v1_dir / "connections.py").read_text(encoding="utf-8")
    sync_jobs_src = (api_v1_dir / "sync_jobs.py").read_text(encoding="utf-8")

    assert "_recovering_job_ids" not in sync_jobs_src, "_recovering_job_ids must be replaced by Redis lock"
    assert "create_task" not in connections_src, "connections.py must not fall back to asyncio.create_task"
    assert "create_task" not in sync_jobs_src, "sync_jobs.py must not fall back to asyncio.create_task"

    suffix = uuid.uuid4().hex[:8]
    admin = User(
        id=uuid.uuid4(),
        username=f"celery_off_{suffix}",
        email=f"celery_off_{suffix}@example.com",
        hashed_password="x",
        full_name="Celery Offline Test",
        is_superadmin=False,
        status=UserStatus.ACTIVE,
    )
    conn = DatabaseConnection(
        id=uuid.uuid4(),
        name=f"conn_off_{suffix}",
        engine_type=DatabaseEngine.POSTGRESQL,
        host="10.0.0.5",
        port=5432,
        database_name=f"db_{suffix}",
        owner="owner",
        kek_version=1,
        encrypted_dek=b"dek",
        encrypted_credentials=b"creds",
        custom_params={},
    )
    test_db_session.add_all([admin, conn])
    await test_db_session.flush()
    test_db_session.add(
        PermissionRule(
            user_id=admin.id,
            resource_type=ResourceType.GLOBAL,
            action=PermissionAction.MANAGE_CONNECTIONS,
            effect=PermissionEffect.ALLOW,
        )
    )
    await test_db_session.flush()

    async def _override_db():
        yield test_db_session

    async def _override_user():
        return UserContext(user=admin, role_ids=[], is_superadmin=False, group_ids=[])

    app.dependency_overrides[get_db_session] = _override_db
    app.dependency_overrides[get_current_user] = _override_user
    try:
        mock_inspect = MagicMock()
        mock_inspect.ping.return_value = {}
        with patch("backend.src.core.celery_app.celery_app.control.inspect", return_value=mock_inspect):
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                r = await client.post(f"/api/v1/connections/{conn.id}/sync")
                assert r.status_code == 503, f"Expected 503 when Celery is offline, got {r.status_code}"
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_streaming_export_honors_rbac_handles_empty_and_cleanup_expires_old_jobs(
    test_db_session: AsyncSession,
    tmp_path: Path,
) -> None:
    from backend.src.services.workers.tasks import cleanup_expired_exports_async

    suffix = uuid.uuid4().hex[:8]
    user = User(
        id=uuid.uuid4(),
        username=f"exp_u_{suffix}",
        email=f"exp_u_{suffix}@example.com",
        hashed_password="x",
        full_name="Export User",
        is_superadmin=False,
        status=UserStatus.ACTIVE,
    )
    unpriv_user = User(
        id=uuid.uuid4(),
        username=f"exp_empty_{suffix}",
        email=f"exp_empty_{suffix}@example.com",
        hashed_password="x",
        full_name="Empty Export User",
        is_superadmin=False,
        status=UserStatus.ACTIVE,
    )
    conn = DatabaseConnection(
        id=uuid.uuid4(),
        name=f"conn_exp_{suffix}",
        engine_type=DatabaseEngine.POSTGRESQL,
        host="10.0.0.5",
        port=5432,
        database_name=f"db_exp_{suffix}",
        owner="owner",
        kek_version=1,
        encrypted_dek=b"dek",
        encrypted_credentials=b"creds",
        custom_params={},
    )
    schema = DatabaseSchema(id=uuid.uuid4(), connection_id=conn.id, name=f"sch_exp_{suffix}")
    ok_tbl = CatalogTable(id=uuid.uuid4(), schema_id=schema.id, name=f"tbl_ok_{suffix}", table_type=TableType.TABLE)
    denied_tbl = CatalogTable(id=uuid.uuid4(), schema_id=schema.id, name=f"tbl_no_{suffix}", table_type=TableType.TABLE)
    test_db_session.add_all([user, unpriv_user, conn, schema, ok_tbl, denied_tbl])
    await test_db_session.flush()

    test_db_session.add_all(
        [
            PermissionRule(
                user_id=user.id,
                resource_type=ResourceType.TABLE,
                resource_id=ok_tbl.id,
                action=PermissionAction.VIEW_METADATA,
                effect=PermissionEffect.ALLOW,
            ),
            PermissionRule(
                user_id=user.id,
                resource_type=ResourceType.TABLE,
                resource_id=denied_tbl.id,
                action=PermissionAction.VIEW_METADATA,
                effect=PermissionEffect.DENY,
            ),
        ]
    )
    await test_db_session.flush()

    user_ctx = UserContext(user=user, role_ids=[], is_superadmin=False, group_ids=[])
    empty_ctx = UserContext(user=unpriv_user, role_ids=[], is_superadmin=False, group_ids=[])

    xlsx_path = tmp_path / "export.xlsx"
    count = await report_service.stream_catalog_export(
        session=test_db_session,
        user_ctx=user_ctx,
        export_format="xlsx",
        output_path=xlsx_path,
    )
    assert count == 1
    wb = openpyxl.load_workbook(xlsx_path)
    rows = list(wb.active.iter_rows(values_only=True))
    assert len(rows) == 2
    assert f"tbl_ok_{suffix}" in rows[1]

    csv_path = tmp_path / "export.csv"
    count_csv = await report_service.stream_catalog_export(
        session=test_db_session,
        user_ctx=user_ctx,
        export_format="csv",
        output_path=csv_path,
    )
    assert count_csv == 1
    raw_csv = csv_path.read_bytes()
    assert raw_csv.startswith(b"\xef\xbb\xbf")

    empty_xlsx = tmp_path / "empty.xlsx"
    count_empty = await report_service.stream_catalog_export(
        session=test_db_session,
        user_ctx=empty_ctx,
        export_format="xlsx",
        output_path=empty_xlsx,
    )
    assert count_empty == 0
    assert empty_xlsx.exists()

    # Expired job cleanup
    expired_file = tmp_path / "old_export.csv"
    expired_file.write_text("stale", encoding="utf-8")
    old_job = AsyncJob(
        id=uuid.uuid4(),
        job_type=AsyncJobType.CATALOG_EXPORT,
        status=AsyncJobStatus.COMPLETED,
        created_by_user_id=user.id,
        result_path=str(expired_file),
        expires_at=datetime.now(timezone.utc) - timedelta(hours=1),
    )
    test_db_session.add(old_job)
    await test_db_session.flush()

    cleaned = await cleanup_expired_exports_async(test_db_session)
    assert cleaned >= 1
    await test_db_session.refresh(old_job)
    assert old_job.status == AsyncJobStatus.EXPIRED
    assert not expired_file.exists()


@pytest.mark.asyncio
async def test_reports_export_returns_202_and_owner_status_download(
    test_db_session: AsyncSession,
    tmp_path: Path,
) -> None:
    suffix = uuid.uuid4().hex[:8]
    owner = User(
        id=uuid.uuid4(),
        username=f"rep_own_{suffix}",
        email=f"rep_own_{suffix}@example.com",
        hashed_password="x",
        full_name="Report Owner",
        is_superadmin=False,
        status=UserStatus.ACTIVE,
    )
    other = User(
        id=uuid.uuid4(),
        username=f"rep_oth_{suffix}",
        email=f"rep_oth_{suffix}@example.com",
        hashed_password="x",
        full_name="Other User",
        is_superadmin=False,
        status=UserStatus.ACTIVE,
    )
    test_db_session.add_all([owner, other])
    await test_db_session.flush()
    test_db_session.add(
        PermissionRule(
            user_id=owner.id,
            resource_type=ResourceType.GLOBAL,
            action=PermissionAction.EXPORT_REPORTS,
            effect=PermissionEffect.ALLOW,
        )
    )
    await test_db_session.flush()

    current = {"user": owner}

    async def _override_db():
        yield test_db_session

    async def _override_user():
        return UserContext(user=current["user"], role_ids=[], is_superadmin=False, group_ids=[])

    app.dependency_overrides[get_db_session] = _override_db
    app.dependency_overrides[get_current_user] = _override_user
    try:
        with patch("backend.src.services.workers.tasks.generate_catalog_export_task.apply_async") as mock_apply:
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                r_init = await client.get("/api/v1/reports/export?format=xlsx")
                assert r_init.status_code == 202, f"Expected 202 Accepted, got {r_init.status_code}: {r_init.text}"
                body = r_init.json()
                job_id = uuid.UUID(body["job_id"])
                assert body["status"] == "PENDING"
                assert mock_apply.called

                # Owner can poll status -> 200
                r_st = await client.get(f"/api/v1/reports/export/{job_id}/status")
                assert r_st.status_code == 200
                assert r_st.json()["status"] == "PENDING"

                # Download while PENDING -> 409 Conflict
                r_dl_pending = await client.get(f"/api/v1/reports/export/{job_id}/download")
                assert r_dl_pending.status_code == 409

                # Other user -> 403 Forbidden
                current["user"] = other
                r_st_other = await client.get(f"/api/v1/reports/export/{job_id}/status")
                assert r_st_other.status_code == 403

                # Mark COMPLETED with real file -> owner can download 200
                current["user"] = owner
                job_obj = await test_db_session.get(AsyncJob, job_id)
                assert job_obj is not None
                artifact = tmp_path / f"{job_id}.xlsx"
                artifact.write_bytes(b"PK\x03\x04dummy-xlsx")
                job_obj.status = AsyncJobStatus.COMPLETED
                job_obj.result_path = str(artifact)
                job_obj.expires_at = datetime.now(timezone.utc) + timedelta(hours=24)
                await test_db_session.flush()

                r_dl_ok = await client.get(f"/api/v1/reports/export/{job_id}/download")
                assert r_dl_ok.status_code == 200
                assert "attachment" in r_dl_ok.headers.get("content-disposition", "")

                # Mark EXPIRED -> 410 Gone
                job_obj.status = AsyncJobStatus.EXPIRED
                await test_db_session.flush()
                r_dl_exp = await client.get(f"/api/v1/reports/export/{job_id}/download")
                assert r_dl_exp.status_code == 410
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_ai_description_bounded_concurrency_and_celery_task(
    test_db_session: AsyncSession,
) -> None:
    import asyncio
    from backend.src.models.catalog import CatalogColumn
    from backend.src.services.ai.ollama_service import OllamaService
    from backend.src.services.workers.tasks import generate_ai_descriptions_task

    assert generate_ai_descriptions_task is not None
    ollama_service = OllamaService()

    ollama_src = (
        Path(__file__).resolve().parents[2] / "src" / "services" / "ai" / "ollama_service.py"
    ).read_text(encoding="utf-8")
    assert "Semaphore(3)" in ollama_src

    fake_table = CatalogTable(
        id=uuid.uuid4(),
        schema_id=uuid.uuid4(),
        name="wide_table",
        table_type=TableType.TABLE,
    )
    fake_cols = [
        CatalogColumn(
            id=uuid.uuid4(),
            table_id=fake_table.id,
            name=f"col_{i}",
            ordinal_position=i + 1,
            data_type="VARCHAR",
            raw_data_type="varchar(50)",
        )
        for i in range(15)
    ]

    active = 0
    max_active = 0

    async def _fake_llm(prompt: str) -> dict:
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        await asyncio.sleep(0.05)
        active -= 1
        return {"table_description": "desc", "columns": {}}

    with patch.object(ollama_service, "_call_ollama_chat_json", side_effect=_fake_llm):
        await ollama_service.generate_table_and_column_descriptions(
            table=fake_table,
            columns=fake_cols,
            schema_name="public",
            database_name="db",
        )

    assert max_active > 1, f"Expected concurrent LLM batches (>1), got max_active={max_active}"
    assert max_active <= 3, f"Expected bounded concurrency <=3, got max_active={max_active}"


@pytest.mark.asyncio
async def test_generate_ai_descriptions_returns_202_and_owner_status(
    test_db_session: AsyncSession,
) -> None:
    suffix = uuid.uuid4().hex[:8]
    owner = User(
        id=uuid.uuid4(),
        username=f"ai_own_{suffix}",
        email=f"ai_own_{suffix}@example.com",
        hashed_password="x",
        full_name="AI Owner",
        is_superadmin=False,
        status=UserStatus.ACTIVE,
    )
    other = User(
        id=uuid.uuid4(),
        username=f"ai_oth_{suffix}",
        email=f"ai_oth_{suffix}@example.com",
        hashed_password="x",
        full_name="AI Other",
        is_superadmin=False,
        status=UserStatus.ACTIVE,
    )
    conn = DatabaseConnection(
        id=uuid.uuid4(),
        name=f"conn_ai_{suffix}",
        engine_type=DatabaseEngine.POSTGRESQL,
        host="10.0.0.5",
        port=5432,
        database_name=f"db_ai_{suffix}",
        owner="owner",
        kek_version=1,
        encrypted_dek=b"dek",
        encrypted_credentials=b"creds",
        custom_params={},
    )
    schema = DatabaseSchema(id=uuid.uuid4(), connection_id=conn.id, name=f"sch_ai_{suffix}")
    table = CatalogTable(id=uuid.uuid4(), schema_id=schema.id, name=f"tbl_ai_{suffix}", table_type=TableType.TABLE)
    test_db_session.add_all([owner, other, conn, schema, table])
    await test_db_session.flush()
    test_db_session.add(
        PermissionRule(
            user_id=owner.id,
            resource_type=ResourceType.TABLE,
            resource_id=table.id,
            action=PermissionAction.EDIT_DESCRIPTION,
            effect=PermissionEffect.ALLOW,
        )
    )
    await test_db_session.flush()

    current = {"user": owner}

    async def _override_db():
        yield test_db_session

    async def _override_user():
        return UserContext(user=current["user"], role_ids=[], is_superadmin=False, group_ids=[])

    app.dependency_overrides[get_db_session] = _override_db
    app.dependency_overrides[get_current_user] = _override_user
    try:
        with patch("backend.src.api.v1.ai.has_active_celery_worker", return_value=True), \
             patch("backend.src.services.workers.tasks.generate_ai_descriptions_task.apply_async") as mock_apply:
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                r = await client.post(f"/api/v1/tables/{table.id}/generate-ai-descriptions")
                assert r.status_code == 202, f"Expected 202 Accepted, got {r.status_code}: {r.text}"
                body = r.json()
                job_id = uuid.UUID(body["job_id"])
                assert body["status"] == "PENDING"
                assert mock_apply.called

                r_st = await client.get(f"/api/v1/ai/jobs/{job_id}/status")
                assert r_st.status_code == 200
                assert r_st.json()["status"] == "PENDING"

                current["user"] = other
                r_oth = await client.get(f"/api/v1/ai/jobs/{job_id}/status")
                assert r_oth.status_code == 403
    finally:
        app.dependency_overrides.clear()
