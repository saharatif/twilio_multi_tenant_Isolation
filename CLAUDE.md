# Aria Tenant Isolation — CLAUDE.md

Multi-tenant data isolation for Aria: shared ECS Fargate + Aurora PostgreSQL + ArangoDB Cloud.
Each medical practice's patient data is completely isolated — Practice A cannot see Practice B's data under any circumstances.

---

## Project layout

```
.
├── rls.sql                  # Postgres RLS migration — run once by the owner role
├── init-db.sh               # Docker init: creates aria_app role, then rls.sql applies
├── docker-compose.yml       # Local Postgres with correct role separation
├── .env                     # Local env vars (never commit)
├── pyproject.toml           # Dependencies
│
├── tenant_context.py        # contextvars "badge" — the per-request tenant identity
├── db.py                    # SQLAlchemy engine + TenantSyncSession + enforce_tenant_isolation
├── models.py                # ORM models (Patient, Appointment, TenantDirectory)
├── auth.py                  # JWT verification FastAPI dependency
├── middleware.py            # bind_tenant (REST) + bind_tenant_from_twilio (webhooks)
├── twilio_webhook.py        # Inbound call route: Twilio signature → tenant → data → TwiML
├── call_handler.py          # Stub call logic (replace with real IVR/AI)
├── arango_db.py             # Per-tenant ArangoDB database selection + provisioning
├── main.py                  # FastAPI app, REST endpoints wired to bind_tenant
└── test_tenant_isolation.py # Pytest suite: RLS, config-drift, app guard, API sweep
```

---

## How the isolation works (layered defence)

### Layer 1 — Postgres Row-Level Security (`rls.sql`)
The database-level backstop. Lives inside Postgres itself — application bugs cannot disable it.

- `app.current_tenant()` reads `app.current_tenant_id` from the session config; returns `NULL` when unset (fail closed, never fail open).
- `FORCE ROW LEVEL SECURITY` means even the table owner is subject to the policy.
- `aria_app` has no `BYPASSRLS` and is not the table owner — there is no privilege a bug could exploit.
- `WITH CHECK` on the policy guards INSERTs and UPDATEs, not just SELECTs.
- `server_default = app.current_tenant()` on `tenant_id` columns means Postgres fills in the value if application code omits it.

### Layer 2 — Session middleware (`db.py`)
`enforce_tenant_isolation` is a SQLAlchemy event listener attached to `TenantSyncSession` the class, not a helper the developer must remember to call. It fires on every transaction and sets `app.current_tenant_id` before any developer query runs. Result: even a `SELECT * FROM patients` with no `WHERE` clause returns only the current tenant's rows.

If no tenant context is bound at all, it raises `TenantContextError` immediately — there is no silent unscoped path.

### Layer 3 — Request middleware (`middleware.py` + `auth.py`)
`bind_tenant` is a FastAPI dependency. It reads `tenant_id` from a verified JWT claim (cryptographically signed — the caller cannot forge it) and binds `TenantContext` for the request lifetime. It resets the context in a `finally` block so it never leaks to the next request.

For Twilio webhooks, `bind_tenant_from_twilio` resolves the tenant from the dialed number (immutable call metadata), after validating the Twilio signature.

### Layer 4 — ArangoDB physical isolation (`arango_db.py`)
ArangoDB has no RLS equivalent. Isolation is physical: one database per tenant (`tenant_{tenant_id.hex}`). A database handle for tenant A simply cannot address tenant B's collections.

---

## Request flow: Twilio inbound call

```
Twilio → POST /voice/inbound
  │
  ├─ 1. Verify X-Twilio-Signature (twilio_webhook.py)
  │      └─ reject 403 if forged
  │
  ├─ 2. Resolve tenant from "To" number (middleware.py → AsyncGlobalSession → tenant_directory)
  │      └─ reject + TwiML reject() if number unknown
  │
  ├─ 3. set_tenant_context(TenantContext(tenant_id=...))    ← badge issued
  │
  ├─ 4. handle_inbound_call(form, tenant)
  │      ├─ Postgres queries via AsyncTenantSession → enforce_tenant_isolation fires
  │      │    → SET LOCAL app.current_tenant_id = '<tenant_id>'
  │      │    → RLS silently scopes every query
  │      └─ ArangoDB access via tenant_db() → returns handle for tenant_<hex> only
  │
  └─ 5. reset_tenant_context(token)    ← badge revoked (always, in finally)
```

## Request flow: REST API call

```
Client → GET /patients   Authorization: Bearer <jwt>
  │
  ├─ 1. verify_jwt() (auth.py) — validates RS256 signature, issuer, audience, expiry
  │
  ├─ 2. bind_tenant() (middleware.py) — reads tenant_id from claims, calls set_tenant_context
  │
  ├─ 3. tenant_session() (db.py) — opens AsyncTenantSession, triggers enforce_tenant_isolation
  │       → SET LOCAL app.current_tenant_id = '<tenant_id>'
  │
  ├─ 4. SELECT * FROM patients   (no WHERE needed — RLS appends the filter)
  │
  └─ 5. reset_tenant_context(token)   (bind_tenant finally block)
```

---

## Setup steps

### 1. Install dependencies

```bash
uv venv
source .venv/bin/activate
uv pip install -e ".[test]"
```

### 2. Start Postgres

```bash
docker compose up -d
```

This starts Postgres 16, runs `init-db.sh` (creates `aria_app` role) and then `rls.sql` (creates tables, RLS policies, grants). Both run as `aria_owner` — the privileged migration role. The app never uses this role.

Wait for healthy:
```bash
docker compose ps        # State should be "healthy"
```

### 3. Configure environment

```bash
cp .env .env.local       # or just edit .env directly
```

Key vars:
| Variable | Purpose |
|---|---|
| `PG_APP_USER` | Least-privilege Postgres role (default: `aria_app`) |
| `PG_PASSWORD` | Password for `aria_app` |
| `PG_HOST` | Postgres host (default: `localhost`) |
| `PG_DATABASE` | Database name (default: `aria`) |
| `JWT_ISSUER` | Identity provider issuer URL |
| `JWT_AUDIENCE` | JWT audience claim |
| `JWT_JWKS_URL` | JWKS endpoint for public key rotation |
| `TWILIO_AUTH_TOKEN` | Used to validate `X-Twilio-Signature` |
| `PUBLIC_BASE_URL` | Your public HTTPS base URL (must match what Twilio signs) |
| `ARANGO_URL` | ArangoDB endpoint |
| `TEST_APP_DSN` | DSN for pytest, must connect as `aria_app` (not owner) |

### 4. Run the API

```bash
uvicorn main:app --reload
```

API available at `http://localhost:8000`. Interactive docs at `http://localhost:8000/docs`.

### 5. Provision a tenant (local testing)

```bash
# Register a phone number for a tenant (replace UUIDs as needed)
curl -X POST http://localhost:8000/admin/tenants \
  -H "Content-Type: application/json" \
  -d '{"phone": "+15551234567", "tenant_id": "00000000-0000-0000-0000-000000000001"}'
```

### 6. Run tests

```bash
export TEST_APP_DSN="postgresql://aria_app:aria_app_password@localhost/aria"
pytest test_tenant_isolation.py -v
```

**Critical**: tests must connect as `aria_app`, never as `aria_owner` or a superuser. Testing as a privileged role silently bypasses RLS and makes every RLS test pass even if production leaks.

---

## Adding a new tenant-scoped table

1. Add a `CREATE TABLE` block to `rls.sql` with `tenant_id uuid NOT NULL DEFAULT app.current_tenant()`.
2. Copy the RLS block (ENABLE, FORCE, ALTER COLUMN DEFAULT, CREATE POLICY, GRANT) for the new table.
3. Add the ORM model to `models.py` with `server_default=text("app.current_tenant()")` on `tenant_id`.
4. Add the new endpoint's path to `CROSS_TENANT_ENDPOINTS` in `test_tenant_isolation.py`.

## Adding a new API endpoint

```python
@app.get("/your-resource", dependencies=[Depends(bind_tenant)])
async def your_endpoint():
    async with tenant_session() as session:
        # RLS scopes this automatically — no manual tenant filter needed
        result = await session.execute(select(YourModel))
        ...
```

`bind_tenant` is the mandatory dependency — forgetting it means the session event raises `TenantContextError` in your own local test before any cross-tenant data reaches production.

---

## What this does NOT cover (known gaps)

- **`AsyncGlobalSession` misuse**: nothing prevents a developer from importing the unguarded session for PHI tables by mistake. Enforce via a lint rule (e.g. `ruff` or `pylint` checking import sites) and code review.
- **ArangoDB app-role separation**: the mockup uses root credentials for both provisioning and runtime. Production should create a per-tenant ArangoDB user with access only to that tenant's database.
- **Cross-tenant API sweep fixtures**: `test_tenant_isolation.py` has the parametrized sweep but the `client`/`token_tenant_a`/`tenant_b_resource_id` fixtures are stubs — wire them to your test FastAPI client and a real JWT-issuing fixture.
- **Migrations after go-live**: `rls.sql` is a one-shot schema. Use Alembic for subsequent migrations; run them as `aria_owner`, never as `aria_app`.

---

## Key design decisions

| Decision | Reason |
|---|---|
| RLS lives in Postgres, not app code | Survives application bugs — there's no privilege level a bug could exploit |
| `FORCE ROW LEVEL SECURITY` | Closes the loophole where the table owner bypasses its own policy |
| `app.current_tenant()` returns NULL when unset | Fail closed: NULL never equals any tenant_id, so an unset context returns zero rows, not all rows |
| Listener on session *class*, not a helper function | New engineers can't reach the DB through `TenantSyncSession` without either getting a scoped query or an explicit error |
| `set_config(..., true)` = `SET LOCAL` | Transaction-scoped: value cannot leak across pooled connections (RDS Proxy safe) |
| Tenant from JWT claim, never request body | Signed by the identity provider — the caller cannot forge or tamper with it |
| ArangoDB: one database per tenant | Physical isolation because ArangoDB has no RLS equivalent |
