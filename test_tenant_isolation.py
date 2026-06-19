"""
Run against a REAL Postgres (Docker / testcontainers), connected as the
actual least-privilege app role (aria_app) — never as a superuser or the
table owner, and never against SQLite.

RLS doesn't exist in SQLite, and testing as a privileged role silently
bypasses RLS, so either mistake makes every test below pass while
production still leaks.

    export TEST_APP_DSN="postgresql://aria_app:aria_app_password@localhost/aria_test"
    pytest test_tenant_isolation.py -v
"""
import os
from uuid import uuid4

import asyncpg
import pytest

APP_DSN = os.environ.get("TEST_APP_DSN", "postgresql://aria_app:aria_app_password@localhost/aria_test")


# ------------------------------------------------------------------
# Fixtures
# ------------------------------------------------------------------

@pytest.fixture
async def conn():
    c = await asyncpg.connect(APP_DSN)
    tx = c.transaction()
    await tx.start()
    yield c
    await tx.rollback()  # nothing persists between tests
    await c.close()


async def _set_tenant(conn, tenant_id):
    await conn.execute(
        "SELECT set_config('app.current_tenant_id', $1, true)", str(tenant_id)
    )


async def _clear_tenant(conn):
    await conn.execute("SELECT set_config('app.current_tenant_id', '', true)")


@pytest.fixture
async def seeded(conn):
    """Seeds two tenants' patients using real tenant context — not a backdoor write."""
    tenant_a, tenant_b = uuid4(), uuid4()
    await _set_tenant(conn, tenant_a)
    await conn.execute("INSERT INTO patients (last_name, first_name) VALUES ('A-Smith', 'Alice'), ('A-Jones', 'Alan')")
    await _set_tenant(conn, tenant_b)
    await conn.execute("INSERT INTO patients (last_name, first_name) VALUES ('B-Smith', 'Bob')")
    return tenant_a, tenant_b


# ------------------------------------------------------------------
# Q1 / Q2 — RLS backstop: a bug or an omitted filter cannot leak data
# ------------------------------------------------------------------

@pytest.mark.asyncio
async def test_omitted_filter_still_scopes_to_current_tenant(conn, seeded):
    """Core Q2 case: a query with NO tenant_id filter returns only the
    current tenant's rows."""
    tenant_a, tenant_b = seeded
    await _set_tenant(conn, tenant_a)
    rows = await conn.fetch("SELECT tenant_id FROM patients")  # no WHERE clause
    assert {r["tenant_id"] for r in rows} == {tenant_a}
    assert tenant_b not in {r["tenant_id"] for r in rows}


@pytest.mark.asyncio
async def test_no_tenant_context_returns_nothing_not_everything(conn, seeded):
    """Fail closed: missing context must never be 'all tenants'."""
    await _clear_tenant(conn)
    rows = await conn.fetch("SELECT * FROM patients")
    assert rows == []


@pytest.mark.asyncio
async def test_cannot_insert_into_another_tenant(conn, seeded):
    """WITH CHECK rejects a write aimed at the wrong tenant."""
    tenant_a, tenant_b = seeded
    await _set_tenant(conn, tenant_a)
    with pytest.raises(asyncpg.exceptions.InsufficientPrivilegeError):
        await conn.execute(
            "INSERT INTO patients (tenant_id, last_name, first_name) VALUES ($1, 'X', 'Y')",
            tenant_b,
        )


@pytest.mark.asyncio
async def test_insert_without_tenant_id_autostamps_correctly(conn, seeded):
    """server_default on tenant_id fills in correctly when omitted."""
    tenant_a, _ = seeded
    await _set_tenant(conn, tenant_a)
    await conn.execute("INSERT INTO patients (last_name, first_name) VALUES ('Y-NoTenant', 'Z')")
    stamped = await conn.fetchval(
        "SELECT tenant_id FROM patients WHERE last_name = 'Y-NoTenant'"
    )
    assert stamped == tenant_a


@pytest.mark.asyncio
async def test_cannot_update_a_row_out_of_its_tenant(conn, seeded):
    """WITH CHECK also guards UPDATEs, not just INSERTs."""
    tenant_a, tenant_b = seeded
    await _set_tenant(conn, tenant_a)
    with pytest.raises(asyncpg.exceptions.InsufficientPrivilegeError):
        await conn.execute(
            "UPDATE patients SET tenant_id = $1 WHERE last_name = 'A-Smith'",
            tenant_b,
        )


# ------------------------------------------------------------------
# Config-drift guard — catches re-granted privileges that silently
# disable the whole scheme. Run in CI AND periodically against prod.
# ------------------------------------------------------------------

@pytest.mark.asyncio
async def test_app_role_cannot_bypass_rls(conn):
    bypass = await conn.fetchval(
        "SELECT rolbypassrls FROM pg_roles WHERE rolname = current_user"
    )
    assert bypass is False


@pytest.mark.asyncio
async def test_app_role_is_not_superuser(conn):
    is_super = await conn.fetchval(
        "SELECT rolsuper FROM pg_roles WHERE rolname = current_user"
    )
    assert is_super is False


@pytest.mark.asyncio
async def test_patients_table_forces_rls(conn):
    forced = await conn.fetchval(
        "SELECT relforcerowsecurity FROM pg_class WHERE relname = 'patients'"
    )
    assert forced is True


@pytest.mark.asyncio
async def test_app_role_does_not_own_patients_table(conn):
    owner = await conn.fetchval(
        "SELECT tableowner FROM pg_tables WHERE tablename = 'patients'"
    )
    assert owner != "aria_app", (
        "aria_app owns patients — isolation now depends solely on "
        "FORCE ROW LEVEL SECURITY with no ownership separation"
    )


# ------------------------------------------------------------------
# Q3 — Application guard: session without context fails loudly
# ------------------------------------------------------------------

@pytest.mark.asyncio
async def test_session_without_context_raises_immediately():
    from sqlalchemy import text as sa_text
    from db import AsyncTenantSession
    from tenant_context import TenantContextError

    with pytest.raises(TenantContextError):
        async with AsyncTenantSession() as session:
            async with session.begin():
                await session.execute(sa_text("SELECT 1"))


@pytest.mark.asyncio
async def test_session_with_context_succeeds():
    from sqlalchemy import text as sa_text
    from db import AsyncTenantSession
    from tenant_context import TenantContext, set_tenant_context, reset_tenant_context

    token = set_tenant_context(TenantContext(tenant_id=uuid4(), request_id="test"))
    try:
        async with AsyncTenantSession() as session:
            async with session.begin():
                result = await session.execute(sa_text("SELECT 1"))
                assert result.scalar() == 1
    finally:
        reset_tenant_context(token)


# ------------------------------------------------------------------
# Cross-tenant API sweep — catches a leaky endpoint before code review.
# Wire `client`, `token_tenant_a`, `tenant_b_resource_id`, `tenant_a_id`
# fixtures to your actual test app setup (httpx AsyncClient + seeded JWTs).
# ------------------------------------------------------------------

CROSS_TENANT_ENDPOINTS = [
    "/patients/{id}",
    "/appointments/{id}",
]


@pytest.mark.parametrize("path_template", CROSS_TENANT_ENDPOINTS)
@pytest.mark.asyncio
async def test_endpoint_does_not_leak_cross_tenant(
    client, token_tenant_a, tenant_b_resource_id, path_template
):
    url = path_template.format(id=tenant_b_resource_id)
    response = await client.get(url, headers={"Authorization": f"Bearer {token_tenant_a}"})
    assert response.status_code in (403, 404)


@pytest.mark.asyncio
async def test_list_endpoint_only_returns_callers_own_tenant(client, token_tenant_a, tenant_a_id):
    response = await client.get("/patients", headers={"Authorization": f"Bearer {token_tenant_a}"})
    assert response.status_code == 200
    body = response.json()
    assert all(p["tenant_id"] == str(tenant_a_id) for p in body)
