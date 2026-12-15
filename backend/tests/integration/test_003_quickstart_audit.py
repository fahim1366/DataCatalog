from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]

MODIFIED_BACKEND_FILES = [
    "backend/src/main.py",
    "backend/src/core/config.py",
    "backend/src/core/database.py",
    "backend/src/core/redis_lock.py",
    "backend/src/core/ssrf.py",
    "backend/src/models/ai_embeddings.py",
    "backend/src/models/async_jobs.py",
    "backend/src/models/catalog.py",
    "backend/src/models/rbac.py",
    "backend/src/api/dependencies/rbac.py",
    "backend/src/api/v1/auth.py",
    "backend/src/api/v1/permissions.py",
    "backend/src/api/v1/roles.py",
    "backend/src/api/v1/users.py",
    "backend/src/api/v1/groups.py",
    "backend/src/api/v1/audit_logs.py",
    "backend/src/api/v1/tags.py",
    "backend/src/api/v1/ingestion.py",
    "backend/src/api/v1/versions.py",
    "backend/src/api/v1/statistics.py",
    "backend/src/api/v1/drift.py",
    "backend/src/api/v1/tables.py",
    "backend/src/api/v1/connections.py",
    "backend/src/api/v1/db_users.py",
    "backend/src/api/v1/sync_jobs.py",
    "backend/src/api/v1/reports.py",
    "backend/src/api/v1/ai.py",
    "backend/src/api/v1/categories.py",
    "backend/src/services/ai/ollama_service.py",
    "backend/src/services/catalog/search_service.py",
    "backend/src/services/rbac/category_service.py",
    "backend/src/services/reporting/report_service.py",
    "backend/src/services/workers/tasks.py",
]

MODIFIED_FRONTEND_FILES = [
    "frontend/src/environments/environment.ts",
    "frontend/src/environments/environment.prod.ts",
    "frontend/src/app/features/access-control/users/user-management.component.ts",
    "frontend/src/app/features/access-control/roles/role-management.component.ts",
    "frontend/src/app/features/auth/login.component.ts",
    "frontend/src/app/features/catalog/components/table-virtual-scroll/table-virtual-scroll.component.html",
    "frontend/src/app/features/catalog/components/table-virtual-scroll/table-virtual-scroll.component.ts",
]


def test_modified_files_have_no_utf8_bom_or_todos() -> None:
    for rel_path in MODIFIED_BACKEND_FILES + MODIFIED_FRONTEND_FILES:
        p = REPO_ROOT / rel_path
        assert p.exists(), f"Expected file missing: {rel_path}"
        raw = p.read_bytes()
        assert not raw.startswith(b"\xef\xbb\xbf"), f"UTF-8 BOM detected in {rel_path}"
        txt = raw.decode("utf-8")
        assert "# TODO" not in txt and "// TODO" not in txt, f"TODO marker found in {rel_path}"


def test_backend_modified_files_have_no_create_all_create_task_or_hardcoded_roles() -> None:
    for rel_path in MODIFIED_BACKEND_FILES:
        txt = (REPO_ROOT / rel_path).read_text(encoding="utf-8")
        assert "create_all" not in txt, f"create_all found in {rel_path}"
        assert "create_task" not in txt, f"asyncio.create_task found in {rel_path}"

    auth_txt = (REPO_ROOT / "backend/src/api/v1/auth.py").read_text(encoding="utf-8")
    for role_lit in ('"STEWARD"', '"ANALYST"', '"ADMIN"'):
        assert role_lit not in auth_txt, f"Hardcoded role name {role_lit} found in auth.py"

    rbac_txt = (REPO_ROOT / "backend/src/api/dependencies/rbac.py").read_text(encoding="utf-8")
    assert not re.search(r"WITH\s+RECURSIVE", rbac_txt, re.IGNORECASE), "WITH RECURSIVE found in rbac.py"
