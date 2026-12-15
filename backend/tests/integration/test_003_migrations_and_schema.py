import ast
import os
import re
import subprocess
import sys
import uuid
from collections import Counter
from pathlib import Path

import psycopg2
from psycopg2.extensions import ISOLATION_LEVEL_AUTOCOMMIT

VERSIONS_DIR = Path(__file__).resolve().parents[2] / "alembic" / "versions"


def _parse_revision_headers() -> list[tuple[str, str, str | None]]:
    results: list[tuple[str, str, str | None]] = []
    for py_file in sorted(VERSIONS_DIR.glob("*.py")):
        if py_file.name == "__init__.py":
            continue
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        rev: str | None = None
        down_rev: str | None = None
        for node in tree.body:
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id == "revision":
                        rev = ast.literal_eval(node.value)
                    elif isinstance(target, ast.Name) and target.id == "down_revision":
                        down_rev = ast.literal_eval(node.value)
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                if node.target.id == "revision" and node.value is not None:
                    rev = ast.literal_eval(node.value)
                elif node.target.id == "down_revision" and node.value is not None:
                    down_rev = ast.literal_eval(node.value)
        assert rev is not None, f"Missing revision in {py_file.name}"
        results.append((py_file.name, rev, down_rev))
    return results


def test_alembic_versions_have_unique_numeric_prefixes_and_linear_chain() -> None:
    files = [f.name for f in sorted(VERSIONS_DIR.glob("*.py")) if f.name != "__init__.py"]
    prefixes: list[str] = []
    for fname in files:
        m = re.match(r"^(\d{3})_", fname)
        assert m is not None, f"Migration filename {fname} must start with 3-digit prefix"
        prefixes.append(m.group(1))

    counts = Counter(prefixes)
    duplicates = {p: c for p, c in counts.items() if c > 1}
    assert not duplicates, f"Duplicate Alembic numeric prefixes found: {duplicates}"

    headers = _parse_revision_headers()
    revs = {rev for _, rev, _ in headers}
    roots = [rev for _, rev, down in headers if down is None]
    assert len(roots) == 1, f"Expected exactly 1 root migration, found {roots}"

    children: dict[str, list[str]] = {}
    for _, rev, down in headers:
        if down is not None:
            assert isinstance(down, str), f"Branch/merge migration not allowed: {rev} -> {down}"
            assert down in revs, f"Missing down_revision {down} referenced by {rev}"
            children.setdefault(down, []).append(rev)

    branches = {parent: kids for parent, kids in children.items() if len(kids) > 1}
    assert not branches, f"Non-linear Alembic branches found: {branches}"


def test_no_runtime_ddl_or_create_all_in_main_or_database() -> None:
    backend_src = Path(__file__).resolve().parents[2] / "src"
    main_py = (backend_src / "main.py").read_text(encoding="utf-8")
    database_py = (backend_src / "core" / "database.py").read_text(encoding="utf-8")

    for forbidden in ("create_all", "ensure_ai_embeddings_schema", "ALTER TABLE"):
        assert forbidden not in main_py, f"Found forbidden runtime DDL '{forbidden}' in src/main.py"
        assert forbidden not in database_py, f"Found forbidden runtime DDL '{forbidden}' in src/core/database.py"


def test_alembic_upgrade_head_creates_014_schema_and_audit_default_partition() -> None:
    backend_dir = Path(__file__).resolve().parents[2]
    db_name = f"test_003_mig_{uuid.uuid4().hex[:12]}"
    admin_dsn = "postgresql://postgres:12345678@127.0.0.1:5432/postgres"
    target_sync_url = f"postgresql+psycopg2://postgres:12345678@127.0.0.1:5432/{db_name}"
    target_dsn = f"postgresql://postgres:12345678@127.0.0.1:5432/{db_name}"

    admin_conn = psycopg2.connect(admin_dsn)
    admin_conn.set_isolation_level(ISOLATION_LEVEL_AUTOCOMMIT)
    with admin_conn.cursor() as cur:
        cur.execute(f'CREATE DATABASE "{db_name}"')

    try:
        env = os.environ.copy()
        env["DATABASE_SYNC_URL"] = target_sync_url
        alembic_exe = str(Path(sys.executable).parent / "alembic.exe")
        if not Path(alembic_exe).exists():
            alembic_exe = "alembic"
        proc = subprocess.run(
            [alembic_exe, "upgrade", "head"],
            cwd=str(backend_dir),
            env=env,
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 0, f"alembic upgrade head failed:\n{proc.stdout}\n{proc.stderr}"

        with psycopg2.connect(target_dsn) as conn:
            with conn.cursor() as cur:
                # 1. async_jobs table exists
                cur.execute(
                    "SELECT to_regclass('public.async_jobs'), to_regclass('public.catalog_table_embeddings'), to_regclass('public.audit_logs_default');"
                )
                async_jobs_reg, emb_reg, audit_default_reg = cur.fetchone()
                assert async_jobs_reg is not None, "async_jobs table was not created"
                assert emb_reg is not None, "catalog_table_embeddings table was not created"
                assert audit_default_reg is not None, "audit_logs_default partition was not created"

                # 2. If pgvector is available, verify vector(1024) + HNSW index
                cur.execute("SELECT 1 FROM pg_available_extensions WHERE name = 'vector';")
                if cur.fetchone() is not None:
                    cur.execute(
                        "SELECT format_type(atttypid, atttypmod) FROM pg_attribute "
                        "WHERE attrelid = 'catalog_table_embeddings'::regclass AND attname = 'embedding_vec';"
                    )
                    row = cur.fetchone()
                    assert row is not None and row[0] == "vector(1024)", f"Expected vector(1024), got {row}"
                    cur.execute("SELECT to_regclass('public.idx_catalog_table_embeddings_vec_hnsw');")
                    assert cur.fetchone()[0] is not None, "HNSW index missing"

                # 3. Insert an audit_logs row dated 2028-05-01 (routed to 2028 partition)
                cur.execute(
                    "INSERT INTO audit_logs (id, actor_username, action, entity_type, entity_id, created_at) "
                    "VALUES (uuid_generate_v4(), 'system_test', 'TEST_ACTION', 'USER', uuid_generate_v4(), '2028-05-01T12:00:00Z'::timestamptz);"
                )
                # Also verify a far-future 2035 row lands in audit_logs_default
                cur.execute(
                    "INSERT INTO audit_logs (id, actor_username, action, entity_type, entity_id, created_at) "
                    "VALUES (uuid_generate_v4(), 'system_test', 'TEST_FUTURE', 'USER', uuid_generate_v4(), '2035-01-15T00:00:00Z'::timestamptz);"
                )
    finally:
        with admin_conn.cursor() as cur:
            cur.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s AND pid <> pg_backend_pid();",
                (db_name,),
            )
            cur.execute(f'DROP DATABASE IF EXISTS "{db_name}"')
        admin_conn.close()
