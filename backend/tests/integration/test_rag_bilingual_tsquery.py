from __future__ import annotations

import uuid
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from backend.src.api.dependencies.rbac import UserContext
from backend.src.models.catalog import CatalogTable, DatabaseSchema, LifecycleStatus, TableType
from backend.src.models.connections import DatabaseConnection, DatabaseEngine
from backend.src.models.identity import User, UserStatus
from backend.src.services.ai import rag_service
from backend.src.services.auth.jwt_service import auth_service


@pytest.mark.asyncio
async def test_ask_catalog_scores_bilingual_persian_and_english_tsquery(
    test_db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
):
    suffix = uuid.uuid4().hex[:8]

    admin_user = User(
        id=uuid.uuid4(),
        username=f"rag_bi_admin_{suffix}",
        email=f"rag_bi_admin_{suffix}@company.internal",
        hashed_password=auth_service.hash_password("SuperSecret#2026"),
        full_name="RAG Bilingual Admin",
        status=UserStatus.ACTIVE,
        is_superadmin=True,
    )
    test_db_session.add(admin_user)

    db_name = f"bi_db_{suffix}"
    conn = DatabaseConnection(
        id=uuid.uuid4(),
        name=f"Bi_Conn_{suffix}",
        engine_type=DatabaseEngine.POSTGRESQL,
        host="127.0.0.1",
        port=5432,
        database_name=db_name,
        default_schema="public",
        owner=admin_user.username,
        encrypted_dek=b"dek",
        encrypted_credentials=b"creds",
        is_active=True,
    )
    test_db_session.add(conn)

    schema = DatabaseSchema(
        id=uuid.uuid4(),
        connection_id=conn.id,
        name="public",
        status=LifecycleStatus.ACTIVE,
    )
    test_db_session.add(schema)

    persian_table = CatalogTable(
        id=uuid.uuid4(),
        schema_id=schema.id,
        name=f"vip_customers_{suffix}",
        table_type=TableType.TABLE,
        approved_description="گزارش مشتری ویژه",
        status=LifecycleStatus.ACTIVE,
    )
    other_table = CatalogTable(
        id=uuid.uuid4(),
        schema_id=schema.id,
        name=f"general_logs_{suffix}",
        table_type=TableType.TABLE,
        approved_description="گزارش عمومی",
        status=LifecycleStatus.ACTIVE,
    )
    test_db_session.add_all([persian_table, other_table])
    await test_db_session.flush()

    captured_candidates: list[dict] = []

    async def fake_synthesize(question: str, candidates: list[dict]) -> dict:
        captured_candidates.extend(candidates)
        return {
            "answer": "پاسخ آزمایشی",
            "cited_table_ids": [str(candidates[0]["table_id"])] if candidates else [],
            "model": "qwen2.5:7b",
        }

    monkeypatch.setattr(rag_service, "_synthesize_rag_answer", fake_synthesize)

    user_ctx = UserContext(user=admin_user, role_ids=[], is_superadmin=True)
    # Query uses Arabic Yeh (\u064a) instead of Persian Yeh (\u06cc)
    result = await rag_service.ask_catalog(
        session=test_db_session,
        user_ctx=user_ctx,
        question="مشتري",
        database_name=db_name,
        top_k=6,
    )

    assert len(captured_candidates) == 2
    by_id = {c["table_id"]: c for c in captured_candidates}
    assert by_id[persian_table.id]["relevance_score"] > 0.0
    assert by_id[persian_table.id]["relevance_score"] > by_id[other_table.id]["relevance_score"]
    assert result["sources"][0]["table_id"] == persian_table.id
