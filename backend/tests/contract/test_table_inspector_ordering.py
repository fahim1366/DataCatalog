import uuid
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from backend.src.core.database import get_db_session
from backend.src.main import app
from backend.src.models.catalog import (
    CatalogColumn,
    CatalogTable,
    ClassificationLevel,
    DatabaseSchema,
    LifecycleStatus,
    TableType,
)
from backend.src.models.connections import DatabaseConnection, DatabaseEngine
from backend.src.models.identity import User, UserStatus
from backend.src.models.rbac import PermissionAction, PermissionEffect, PermissionRule, ResourceType
from backend.src.services.auth.jwt_service import auth_service


@pytest.mark.asyncio
async def test_table_details_columns_sorted_by_ordinal_position(test_db_session: AsyncSession):
    suffix = uuid.uuid4().hex[:8]
    user = User(
        id=uuid.uuid4(),
        username=f"ord_admin_{suffix}",
        email=f"ord_admin_{suffix}@company.internal",
        full_name="Ordering Admin",
        hashed_password=auth_service.hash_password("Pass#2026"),
        is_superadmin=True,
        status=UserStatus.ACTIVE,
    )
    conn = DatabaseConnection(
        id=uuid.uuid4(),
        name=f"ord_conn_{suffix}",
        engine_type=DatabaseEngine.POSTGRESQL,
        host="10.0.0.10",
        port=5432,
        database_name=f"ord_db_{suffix}",
        owner=user.email,
        encrypted_dek=b"k" * 32,
        encrypted_credentials=b"c" * 64,
        is_active=True,
    )
    schema = DatabaseSchema(id=uuid.uuid4(), connection_id=conn.id, name="public")
    table = CatalogTable(
        id=uuid.uuid4(),
        schema_id=schema.id,
        name=f"ord_tbl_{suffix}",
        table_type=TableType.TABLE,
        status=LifecycleStatus.ACTIVE,
    )
    # Insert out-of-order with gaps in ordinal_position
    cols = [
        CatalogColumn(
            id=uuid.uuid4(),
            table_id=table.id,
            name="col_ten",
            ordinal_position=10,
            data_type="varchar",
            raw_data_type="varchar(50)",
            is_nullable=True,
            is_primary_key=False,
            is_foreign_key=False,
            classification_level=ClassificationLevel.PUBLIC,
            status=LifecycleStatus.ACTIVE,
        ),
        CatalogColumn(
            id=uuid.uuid4(),
            table_id=table.id,
            name="col_two",
            ordinal_position=2,
            data_type="uuid",
            raw_data_type="uuid",
            is_nullable=False,
            is_primary_key=True,
            is_foreign_key=False,
            classification_level=ClassificationLevel.INTERNAL,
            status=LifecycleStatus.ACTIVE,
        ),
        CatalogColumn(
            id=uuid.uuid4(),
            table_id=table.id,
            name="col_five",
            ordinal_position=5,
            data_type="bigint",
            raw_data_type="bigint",
            is_nullable=False,
            is_primary_key=False,
            is_foreign_key=False,
            classification_level=ClassificationLevel.INTERNAL,
            status=LifecycleStatus.ACTIVE,
        ),
    ]
    test_db_session.add_all([user, conn, schema, table, *cols])
    await test_db_session.flush()

    token = auth_service.create_access_token(
        {
            "sub": str(user.id),
            "username": user.username,
            "roles": [],
            "is_superadmin": True,
        }
    )

    async def override_db():
        yield test_db_session

    app.dependency_overrides[get_db_session] = override_db
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get(
                f"/api/v1/tables/{table.id}",
                headers={"Authorization": f"Bearer {token}"},
            )
            assert resp.status_code == 200
            returned_cols = resp.json()["columns"]
            assert [c["name"] for c in returned_cols] == ["col_two", "col_five", "col_ten"]
            assert [c["ordinal_position"] for c in returned_cols] == [2, 5, 10]
    finally:
        app.dependency_overrides.pop(get_db_session, None)
