# Feature Specification: Enterprise Hardening, Zero-Trust RBAC, and 800-DB Scale Refactoring (Phase 3)

**Feature Branch**: `003-enterprise-hardening-scale`

**Created**: 2026-12-13

**Status**: Draft

**Input**: User description: "Enterprise Hardening, Zero-Trust RBAC, and 800-DB Scale Refactoring (Phase 3):
1. Security & RBAC: Enforce centralized `require_permission` on `POST/DELETE /api/v1/permissions` (`MANAGE_ROLES`), `POST /api/v1/ingestion/bulk` (`MANAGE_CONNECTIONS`), user admin endpoints (`MANAGE_USERS`), and SQL-pushed `VIEW_METADATA` RBAC on `/tables/{id}/versions`, `/compare`, `/statistics`, `/change-logs`, `/drift`, and `CatalogRoutine` in `/catalog/objects`. Unify RBAC across `rbac.py`, `auth.py`, `audit_logs.py`, and `tags.py` using `user_rule_matches` (User + Group + Role) with DENY precedence; remove all hardcoded role-name checks. Apply SSRF validation (`_validate_target_host` including loopback, link-local, and IPv6) on `create_connection` and `update_connection`.
2. Database & Alembic Discipline: Fix `effective_description` precedence to `APPROVED_FIRST`, add `DEFAULT` partition to `audit_logs` (preventing 2028 failures), replace correlated `WITH RECURSIVE` category CTEs in `build_table_rbac_filter` with a `category_closure` table for sub-100ms p95 at 160k tables, resolve duplicate Alembic revision prefixes, move `catalog_table_embeddings` (with typed `vector(1024)` + HNSW index) into Alembic, and remove runtime `create_all`. Update `search_vector` for Persian/English bilingual search.
3. Enterprise Scale (800 DBs / 160k Tables / 5M Columns): Convert `GET /reports/export` (XLSX/CSV) and `POST /tables/{id}/generate-ai-descriptions` into async Celery jobs (using `openpyxl` `write_only=True` streaming and bounded concurrent LLM batching). Replace unpaginated `GET /tables/tree/physical` and `GET /categories/tree` with lazy-loaded keyset-paginated endpoints. Replace in-memory `_recovering_job_ids` with Redis distributed locks (`SET NX EX`) and remove `asyncio.create_task` fallback from FastAPI web workers.
4. Frontend & DevOps: Refactor Angular `UserManagementComponent` and `RoleManagementComponent` to server-side pagination and RxJS `switchMap`/`forkJoin` (no nested subscribes), fix English strings in `table-virtual-scroll`, gate demo login credentials behind `!environment.production`, and add Kubernetes `/health/live` and `/health/ready` probes."

## Clarifications

### Session 2026-12-13

- Q: How should clients initiate, track, and download asynchronous catalog exports when converting `GET /reports/export` to a Celery background job? → A: Return `202 Accepted` with `job_id` on `GET /reports/export`, poll `GET /reports/export/{job_id}/status`, and stream the file via `GET /reports/export/{job_id}/download` restricted to the requesting user (with 24h TTL cleanup).
- Q: Should SSRF host validation on database connections allow corporate private networks (RFC 1918) while blocking loopback, link-local, and cloud metadata addresses? → A: Allow RFC 1918 private networks (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`), and block loopback, link-local, cloud metadata (`169.254.169.254`), unspecified, multicast, and IPv6 equivalents (including `::ffff:` mapped addresses).
- Q: How should the lazy-loaded keyset-paginated endpoints for physical table and category trees accept hierarchy level and cursor parameters? → A: Accept optional `parent_id` / `node_type` (defaulting to root level when omitted), opaque `cursor`, and `limit` (default 50, max 200), returning `{items, next_cursor, has_more}` for one hierarchy level per request.
- Q: How should the `category_closure` ancestor-descendant table be kept in sync when categories are created, reparented, or deleted? → A: Maintain `category_closure` synchronously in the application service layer within the same DB transaction on create/reparent/delete, with an Alembic data migration to backfill existing categories.
- Q: How should PostgreSQL `search_vector` be configured to index and search both Persian and English metadata? → A: Normalize Persian characters (`ي`→`ی`, `ك`→`ک`, ZWNJ) and combine `simple` + `english` `tsvector` configurations with `pg_trgm` GIN index support for partial/fuzzy matching.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Zero-Trust RBAC & SSRF Protection (Priority: P1)

Security administrators and data stewards need every sensitive operation and metadata read endpoint to enforce unified, zero-trust access control and network host validation so that unauthorized users cannot escalate privileges, bypass explicit deny rules, view restricted table/routine metadata, or probe internal network infrastructure via database connection definitions.

**Why this priority**: Unprotected administrative endpoints, inconsistent permission evaluation, and unvalidated connection hosts expose critical privilege escalation, unauthorized metadata disclosure, and Server-Side Request Forgery (SSRF) risks in enterprise deployments.

**Independent Test**: Can be fully tested by issuing requests as users with varying User, Group, and Role assignments (including conflicting ALLOW and DENY rules) against permission management, user administration, bulk ingestion, table metadata sub-resources, and connection creation/update endpoints, verifying exact allow/deny outcomes and SSRF host rejections.

**Acceptance Scenarios**:

1. **Given** a user without the `MANAGE_ROLES` permission, **When** they attempt to create or delete a permission rule, **Then** the system rejects the request with an authorization error.
2. **Given** a user without the `MANAGE_CONNECTIONS` permission, **When** they trigger bulk metadata ingestion, **Then** the system rejects the request with an authorization error.
3. **Given** a user without the `MANAGE_USERS` permission, **When** they invoke user administration actions, **Then** the system rejects the request with an authorization error.
4. **Given** a user who has an explicit DENY rule on a table or category (via direct user, group, or role assignment) alongside an ALLOW rule from another role or group, **When** they request table versions, version comparisons, statistics, change logs, schema drift, or catalog objects/routines, **Then** the DENY rule takes precedence and the restricted metadata is withheld.
5. **Given** an administrator with a role named differently from any legacy hardcoded role name but granted the required granular permission, **When** they access audit logs, tags, or RBAC-protected actions, **Then** access is granted based solely on unified User + Group + Role permission evaluation without relying on hardcoded role names.
6. **Given** a user with `MANAGE_CONNECTIONS`, **When** they create or update a database connection targeting a loopback address, link-local address, cloud metadata endpoint, or restricted IPv6 address, **Then** the system rejects the host before saving or connecting.

---

### User Story 2 - Enterprise-Scale Catalog Navigation, Exports & AI Enrichment (Priority: P1)

Data catalog users and platform operators working across 800 connected databases, 160,000 tables, and 5,000,000+ columns need tree navigation, full-catalog exports, AI description generation, and background job recovery to operate asynchronously and with bounded memory and latency so that web workers never time out or exhaust memory.

**Why this priority**: At 800-database scale, unpaginated tree responses, synchronous spreadsheet exports, unbounded sequential AI requests, and process-local job locks cause web worker OOM crashes, request timeouts, and duplicate background execution.

**Independent Test**: Can be tested against a catalog seeded with multi-level hierarchies and large table/column counts by paginating physical and category trees, triggering catalog export and AI description jobs, and verifying asynchronous job tracking, streaming output, bounded concurrency, and distributed lock exclusivity across multiple worker processes.

**Acceptance Scenarios**:

1. **Given** a catalog with 800 databases and 160,000 tables, **When** a user expands nodes in the physical table tree or category tree, **Then** the system returns only the requested hierarchy level using lazy-loaded, cursor/keyset-paginated slices rather than loading the entire tree at once.
2. **Given** a user requesting a full or filtered catalog export in spreadsheet or CSV format, **When** they initiate the export, **Then** the system immediately queues an asynchronous background job and streams the generated file without holding the web request open or buffering the entire dataset in memory.
3. **Given** a data steward requesting AI-generated descriptions for a table and its columns, **When** they trigger generation, **Then** the system executes it as an asynchronous background job using bounded concurrent batches and reports job progress/status without blocking web workers.
4. **Given** multiple worker or API instances running concurrently, **When** stale ingestion job recovery runs, **Then** a distributed lock prevents multiple instances from recovering the same job simultaneously, and no in-process web-worker fallback executes heavy background tasks.

---

### User Story 3 - Reliable Schema Migrations, Audit Continuity & Bilingual Search (Priority: P2)

Platform operators and bilingual (Persian/English) catalog users need deterministic database schema management, uninterrupted audit logging beyond 2027, sub-100ms permission-filtered catalog queries, accurate description precedence, and bilingual search indexing so that deployments are reproducible and search/governance remain fast and accurate at scale.

**Why this priority**: Runtime schema creation, duplicate migration prefixes, missing future audit partitions, slow recursive permission CTEs, wrong description precedence, and English-only search indexing cause deployment failures, 2028 audit outages, slow queries at 160k tables, and degraded search quality.

**Independent Test**: Can be tested by running migrations cleanly from an empty database, inserting audit logs dated in 2028+, evaluating `effective_description` with approved vs. AI/source descriptions, measuring permission-filtered query latency at scale, and searching for both Persian and English metadata terms.

**Acceptance Scenarios**:

1. **Given** a clean database environment, **When** all schema migrations run sequentially, **Then** every table, vector embedding store with typed 1024-dimension vectors and approximate nearest-neighbor index, and category closure structure is created strictly through managed migrations with unique sequential revision identifiers and zero runtime schema auto-creation.
2. **Given** an audit event occurring in 2028 or later, **When** the system records the audit log entry, **Then** it succeeds by routing into a default catch-all partition without failing on missing yearly partitions.
3. **Given** a table or column with both an approved human description and an AI-generated or source-extracted description, **When** the effective description is resolved, **Then** the approved description takes precedence (`APPROVED_FIRST`).
4. **Given** a catalog with 160,000 tables and nested category hierarchies, **When** a user queries tables filtered by RBAC permissions, **Then** category inheritance resolves through a precomputed closure structure achieving sub-100ms p95 query response time.
5. **Given** tables and columns containing Persian and English names or descriptions, **When** a user performs a full-text search in either Persian or English, **Then** the search index matches and ranks relevant results accurately for both languages.

---

### User Story 4 - Scalable Admin UI, Localization & Production Readiness (Priority: P2)

System administrators, Persian-speaking catalog users, and DevOps engineers need user and role management screens to paginate server-side without UI freezes, all table views to display consistent Persian text, production builds to hide demo login credentials, and container orchestrators to monitor service liveness and readiness accurately.

**Why this priority**: Client-side loading of large user/role lists degrades admin usability, untranslated English strings break localization consistency, exposed demo credentials pose a security risk in production, and missing readiness/liveness probes impair zero-downtime Kubernetes rollouts.

**Independent Test**: Can be tested by navigating User and Role Management pages with paginated backend responses, inspecting the table virtual-scroll view for Persian localization, verifying production vs. non-production login screen rendering, and querying liveness and readiness endpoints under healthy and degraded dependency states.

**Acceptance Scenarios**:

1. **Given** an administrator opening User Management or Role Management with hundreds or thousands of records, **When** they browse, search, or change pages, **Then** the interface fetches only the requested page from the server using reactive request chaining without nested subscriptions or loading all records into browser memory.
2. **Given** a user viewing the table virtual-scroll interface, **When** column details or empty/status states are rendered, **Then** all user-facing strings appear in consistent Persian RTL without leftover English labels.
3. **Given** the application running in production mode, **When** an unauthenticated user views the login page, **Then** demo login credentials and quick-fill demo controls are hidden and disabled.
4. **Given** a container orchestrator probing the service, **When** it checks the liveness probe, **Then** the service reports whether the process is alive; **When** it checks the readiness probe, **Then** the service verifies critical dependencies (database and cache/broker) before reporting ready to receive traffic.

---

### Edge Cases

- What happens when a user belongs to multiple groups and roles where one grants ALLOW on a parent category and another grants DENY on a child category or specific table? The DENY rule MUST override ALLOW across all principal types (User, Group, Role).
- What happens when a connection host is an IPv6-mapped IPv4 loopback or link-local address (e.g., `::ffff:127.0.0.1` or `fe80::1`) or resolves to an internal metadata IP? SSRF validation MUST inspect both IPv4 and IPv6 normalized addresses and reject restricted ranges.
- What happens when a category is moved or reparented in the hierarchy? The category closure structure MUST be updated consistently so permission inheritance reflects the new hierarchy without stale access.
- What happens when a worker crashes while holding a distributed job recovery lock? The lock's expiration TTL MUST allow another worker to safely acquire recovery after expiry without permanent deadlock.
- What happens when an export job or AI description job is triggered for an empty result set or a table with zero columns? The async job MUST complete cleanly with an empty/header-only export or zero-op summary rather than failing.
- What happens when the readiness probe is called while the database or Redis is temporarily unreachable? The readiness probe MUST return an unhealthy status (HTTP 503) while the liveness probe continues returning healthy (HTTP 200) so orchestrators stop routing traffic without needlessly restarting a healthy process waiting on dependency recovery.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: System MUST enforce centralized permission checks (`MANAGE_ROLES`) on permission rule creation and deletion operations.
- **FR-002**: System MUST enforce centralized permission checks (`MANAGE_CONNECTIONS`) on bulk metadata ingestion operations.
- **FR-003**: System MUST enforce centralized permission checks (`MANAGE_USERS`) on all user administration endpoints.
- **FR-004**: System MUST enforce query-level `VIEW_METADATA` RBAC filtering on table versions, version comparisons, statistics, change logs, schema drift, and catalog routines/objects.
- **FR-005**: System MUST unify RBAC evaluation across RBAC, authentication, audit logs, and tag modules using unified principal matching (User + Group + Role) with strict DENY-overrides-ALLOW precedence, removing all hardcoded role-name checks.
- **FR-006**: System MUST validate target hosts against SSRF risks during both connection creation and connection updates by allowing RFC 1918 private networks (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`) while blocking loopback, link-local, cloud metadata (`169.254.169.254`), unspecified, multicast, and IPv6 equivalents (including `::ffff:` mapped addresses).
- **FR-007**: System MUST resolve `effective_description` using `APPROVED_FIRST` precedence so human-approved descriptions take priority over AI-generated or source descriptions.
- **FR-008**: System MUST include a `DEFAULT` partition on the audit logs table so audit records dated 2028 and beyond are persisted without partition errors.
- **FR-009**: System MUST replace correlated recursive category CTEs in table RBAC filtering with a precomputed `category_closure` structure—backfilled via Alembic migration and maintained synchronously in the category service layer within the same database transaction on create, reparent, and delete—to support sub-100ms p95 query performance at 160,000 tables.
- **FR-010**: System MUST resolve duplicate migration revision prefixes into a single linear migration chain, manage the `catalog_table_embeddings` schema (with typed 1024-dimension vectors and HNSW index) exclusively through migrations, and remove all runtime table auto-creation.
- **FR-011**: System MUST update full-text `search_vector` indexing to normalize Persian characters (`ي`→`ی`, `ك`→`ک`, ZWNJ) and combine `simple` + `english` `tsvector` configurations with `pg_trgm` GIN index support for bilingual Persian and English tokenization, exact matching, and fuzzy/partial search.
- **FR-012**: System MUST execute catalog exports (XLSX/CSV) as asynchronous background jobs using streaming spreadsheet writing rather than synchronous in-memory web responses: `GET /reports/export` MUST return `202 Accepted` with a `job_id`, `GET /reports/export/{job_id}/status` MUST report job progress, and `GET /reports/export/{job_id}/download` MUST stream the generated file exclusively to the requesting user with 24-hour TTL artifact cleanup.
- **FR-013**: System MUST execute AI table/column description generation as asynchronous background jobs with bounded concurrent LLM batching.
- **FR-014**: System MUST replace unpaginated physical table tree and category tree endpoints with lazy-loaded, keyset-paginated endpoints accepting optional `parent_id` / `node_type` (defaulting to root level when omitted), an opaque `cursor`, and `limit` (default 50, max 200), returning `{items, next_cursor, has_more}` for one hierarchy level per request.
- **FR-015**: System MUST replace process-local in-memory job recovery tracking with distributed locks with TTL expiration, and remove in-process web-worker background task fallbacks.
- **FR-016**: Frontend User Management and Role Management views MUST use server-side pagination and flattened reactive streams without nested subscriptions.
- **FR-017**: Frontend table virtual-scroll view MUST display all user-facing labels and messages in consistent Persian RTL without leftover English strings.
- **FR-018**: Frontend login view MUST hide and disable demo login credentials in production builds.
- **FR-019**: System MUST expose separate Kubernetes-compatible liveness (`/health/live`) and readiness (`/health/ready`) endpoints reflecting process health and dependency readiness respectively.

### Key Entities

- **Permission Rule**: Access control rule binding a principal (User, Group, or Role) to a target scope (Global, Connection, Schema, Category, or Table) with an ALLOW or DENY effect.
- **Category Closure**: Precomputed ancestor-descendant mapping table (`ancestor_id`, `descendant_id`, `depth`) enabling constant-depth joins for hierarchical category permission filtering.
- **Audit Log**: Partitioned, immutable security and change record capturing actor, action, target, and timestamp, backed by yearly partitions plus a `DEFAULT` catch-all partition.
- **Catalog Table Embedding**: Semantic vector representation (`vector(1024)`) associated with a catalog table and indexed for approximate nearest-neighbor retrieval.
- **Background Job & Distributed Lock**: Asynchronous unit of work (export, AI description generation, ingestion recovery) coordinated across workers via time-bounded distributed locks.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: 100% of administrative, bulk ingestion, permission management, and sensitive table/routine metadata endpoints enforce centralized User + Group + Role RBAC with DENY-overrides-ALLOW precedence and zero hardcoded role-name checks.
- **SC-002**: 100% of connection creation and update requests targeting loopback, link-local, or restricted IPv4/IPv6 addresses are rejected before network egress or persistence.
- **SC-003**: Permission-filtered table queries across 160,000 tables with hierarchical categories achieve a 95th-percentile (p95) response time under 100ms.
- **SC-004**: Clean database initialization via migrations succeeds in a single linear pass with zero duplicate revision prefixes and zero runtime schema creation, and audit log writes succeed for dates in 2028 and beyond.
- **SC-005**: Catalog exports (XLSX/CSV) and AI description generation return job identifiers immediately (< 500ms) and complete asynchronously without web worker timeouts or OOM failures at 160,000-table / 5,000,000-column scale.
- **SC-006**: Physical table tree and category tree navigation requests return bounded pages in under 200ms per node expansion regardless of total catalog size (800 databases / 160,000 tables).
- **SC-007**: User Management and Role Management UI views load and paginate server-side data without full-dataset browser memory spikes, table virtual-scroll displays 100% Persian user-facing strings, and production builds expose zero demo credentials.
- **SC-008**: Container orchestration liveness and readiness probes accurately distinguish process liveness from dependency readiness (database and cache/broker connectivity).

## Assumptions

- Existing authentication (JWT/session) and envelope encryption mechanisms from Phase 1/2 remain in place and are reused by the unified RBAC layer.
- Connection test and discovery endpoints either already enforce SSRF host validation or will share the same centralized `_validate_target_host` validator.
- Celery workers and Redis are available in deployment environments so removing the web-worker `asyncio.create_task` fallback does not leave background jobs unexecuted.
- Bilingual Persian/English search uses PostgreSQL built-in `simple` and `english` text search configurations alongside the `pg_trgm` extension, with Persian character normalization applied consistently at index and query time.
- Existing category hierarchy mutations all flow through the category service layer, which maintains the `category_closure` table synchronously within the same transaction.
