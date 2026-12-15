# Contract: Health Probes & SSRF Host Validation

**Feature**: `003-enterprise-hardening-scale` (FR-006, FR-019, SC-002, SC-008)

---

## 1. Kubernetes Health Probes

### `GET /health/live` (Liveness)
- **Auth**: None
- **Behavior**: Returns immediately with zero DB/Redis/external calls.
- **Response**: `200 OK`
  ```json
  { "status": "alive" }
  ```

### `GET /health/ready` (Readiness)
- **Auth**: None
- **Behavior**:
  1. Executes `SELECT 1` on PostgreSQL (`AsyncSession` with 2s timeout).
  2. Executes `PING` on Redis (`redis.asyncio` with 2s timeout).
- **Responses**:
  - **Both healthy**: `200 OK`
    ```json
    {
      "status": "ready",
      "checks": { "database": "up", "redis": "up" }
    }
    ```
  - **Either unhealthy**: `503 Service Unavailable`
    ```json
    {
      "status": "not_ready",
      "checks": { "database": "up", "redis": "down" }
    }
    ```

---

## 2. SSRF Host Validation (`backend/src/core/ssrf.py`)

### Function: `validate_target_host(host: str) -> None`
- **Invoked by**: `create_connection`, `update_connection`, `discover_databases`, `test_unsaved_connection`, `test_connection_ping`, `trigger_connection_sync`, `get_database_users`.
- **Allowed**:
  - Public IPv4/IPv6 addresses
  - RFC 1918 corporate private networks: `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`
- **Blocked (raises `HTTPException(400)` with Persian message)**:
  - Empty / whitespace / `"localhost"` / `*.localhost`
  - Loopback: `127.0.0.0/8`, `::1/128`
  - Link-local & Cloud Metadata: `169.254.0.0/16` (including `169.254.169.254`), `fe80::/10`
  - Unspecified: `0.0.0.0/8`, `::/128`
  - Multicast & Reserved: `ip.is_multicast`, `ip.is_reserved`
  - IPv4-mapped IPv6 (`::ffff:0:0/96`): unwrap `ip.ipv4_mapped` and apply all checks above (e.g., `::ffff:127.0.0.1` and `::ffff:169.254.169.254` are rejected).
  - DNS resolution: resolve via `socket.getaddrinfo(clean_host, None)` and validate **all** returned IPs; if DNS resolution fails or returns empty, reject with `400 Bad Request` (do not silently `pass`).
