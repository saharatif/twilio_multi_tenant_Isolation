"""
demo_q2.py — live proof of Q2: "what happens when a query omits the tenant filter?"

Three cases are demonstrated directly against Postgres using the least-privilege
app role (aria_app), which is the same role the production API uses.
The point is to show that the RLS policy in rls.sql is the safety net, not
application code. Even if a developer forgets the WHERE clause entirely,
no data leaks across tenants.
"""

import asyncio
import asyncpg
import os
from dotenv import load_dotenv

# Load PG_HOST, PG_APP_USER, etc. from .env
load_dotenv()

# PG_HOST in .env is stored as "localhost:5433" (host:port together) so we
# split them out here for asyncpg which expects them as separate arguments.
PG_HOST = os.environ.get("PG_HOST", "localhost:5433").split(":")[0]
PG_PORT = int(os.environ.get("PG_HOST", "localhost:5433").split(":")[-1]) \
          if ":" in os.environ.get("PG_HOST", "") else 5433
PG_USER = os.environ.get("PG_APP_USER", "aria_app")
PG_PASS = os.environ.get("PG_PASSWORD", "aria_app_password")
PG_DB   = os.environ.get("PG_DATABASE", "aria")

# The two tenant UUIDs that seed.py created. Fixed so output is predictable.
TENANT_A = "aaaaaaaa-0000-0000-0000-000000000001"  # Riverside Family Clinic
TENANT_B = "bbbbbbbb-0000-0000-0000-000000000002"  # Lakeside Pediatrics


# ------------------------------------------------------------------
# Helper: announce the current tenant to Postgres for this transaction.
#
# set_config('app.current_tenant_id', <uuid>, true) is the SQL equivalent
# of SET LOCAL — the third argument (true) means the value is scoped to
# the current transaction only and resets automatically when it ends.
#
# This is exactly what db.py's enforce_tenant_isolation does on every
# real API request. Here we call it manually so we can control which
# tenant is "active" for each demo query.
# ------------------------------------------------------------------
async def set_tenant(conn, tenant_id: str):
    await conn.execute(
        "SELECT set_config('app.current_tenant_id', $1, true)", tenant_id
    )


# ------------------------------------------------------------------
# CASE 1: SELECT with no WHERE clause at all
#
# Simulates a developer who wrote a completely unfiltered query, e.g.:
#     SELECT * FROM patients
# without any WHERE tenant_id = ... clause.
#
# What should happen: Postgres RLS rewrites the query internally to:
#     SELECT * FROM patients WHERE tenant_id = app.current_tenant()
# The developer's missing filter doesn't matter — RLS adds it.
# ------------------------------------------------------------------
async def case1_select_no_where(conn):
    print("=" * 60)
    print("CASE 1 — SELECT with no WHERE clause (omitted tenant filter)")
    print("=" * 60)

    for label, tid in [("Tenant A", TENANT_A), ("Tenant B", TENANT_B)]:
        # Wrap in a transaction so set_config(..., true) stays active for
        # the SELECT that follows. Without a transaction, SET LOCAL resets
        # after the first statement (each bare statement is its own tx).
        async with conn.transaction():
            await set_tenant(conn, tid)

            # Deliberately no WHERE clause — this is the "buggy" query.
            # RLS will silently scope it to the current tenant.
            rows = await conn.fetch(
                "SELECT id, last_name, first_name, tenant_id FROM patients"
            )

        # After the transaction closes, print what we got.
        # Every row's tenant_id must match the tenant we set — if any row
        # has a different tenant_id, that is a cross-tenant data leak.
        print(f"\n  Context set to: {label}")
        print(f"  Query:          SELECT * FROM patients  ← no WHERE clause")
        print(f"  Rows returned:  {len(rows)}")
        for r in rows:
            tag = "✓" if str(r["tenant_id"]) == tid else "✗ LEAK"
            print(f"    {tag}  {r['first_name']} {r['last_name']}  (tenant_id={r['tenant_id']})")


# ------------------------------------------------------------------
# CASE 2: INSERT that omits tenant_id entirely
#
# Simulates a developer who inserts a new patient but forgets to set
# tenant_id on the object:
#     INSERT INTO patients (last_name, first_name) VALUES ('Doe', 'Jane')
#
# What should happen: the column has a server_default in rls.sql:
#     ALTER TABLE patients ALTER COLUMN tenant_id SET DEFAULT app.current_tenant();
# So Postgres fills in tenant_id from the session setting automatically.
# The WITH CHECK policy then verifies it matches, blocking any mismatch.
#
# We raise an intentional exception at the end to roll back the transaction
# so the demo row does not pollute the seed data.
# ------------------------------------------------------------------
async def case2_insert_missing_tenant_id(conn):
    print("\n" + "=" * 60)
    print("CASE 2 — INSERT omitting tenant_id (server_default fills it in)")
    print("=" * 60)

    try:
        async with conn.transaction():
            await set_tenant(conn, TENANT_A)

            # No tenant_id column in the INSERT — Postgres will use the
            # server_default (app.current_tenant()) to fill it in.
            row = await conn.fetchrow(
                "INSERT INTO patients (last_name, first_name) "
                "VALUES ('Doe', 'Jane') "
                "RETURNING id, tenant_id"  # RETURNING lets us see what Postgres chose
            )

            print(f"\n  Query:   INSERT INTO patients (last_name, first_name) VALUES ('Doe', 'Jane')")
            print(f"  No tenant_id column in the INSERT — Postgres auto-filled it:")
            print(f"  → tenant_id = {row['tenant_id']}")

            correct = str(row["tenant_id"]) == TENANT_A
            print(f"  → Matches current tenant: {'✓ yes' if correct else '✗ NO — BUG'}")

            # Intentionally abort the transaction so this demo row is never
            # committed. The exception is caught below and swallowed.
            raise Exception("intentional rollback — keep seed data clean")

    except Exception as e:
        if "intentional rollback" in str(e):
            print("  (transaction rolled back — demo row was never committed)")
        else:
            raise  # re-raise anything unexpected


# ------------------------------------------------------------------
# CASE 3: No tenant context set at all
#
# Simulates the worst-case scenario: the middleware never ran (e.g.
# a background job that forgot to call set_tenant_context), so
# app.current_tenant_id is empty string / unset.
#
# What should happen (fail-closed design):
#   app.current_tenant() returns NULL when the setting is empty.
#   NULL never equals any tenant_id value in Postgres.
#   So the RLS USING clause (tenant_id = app.current_tenant()) matches
#   zero rows. The unset context becomes a no-op, never a data breach.
#
# The dangerous alternative would be "fail open" — returning all rows
# when no tenant is set. This design explicitly avoids that.
# ------------------------------------------------------------------
async def case3_no_tenant_context(conn):
    print("\n" + "=" * 60)
    print("CASE 3 — No tenant context set at all (fail closed)")
    print("=" * 60)

    async with conn.transaction():
        # Clear the tenant setting to simulate a missing middleware / forgotten context.
        await conn.execute(
            "SELECT set_config('app.current_tenant_id', '', true)"
        )

        # A completely unguarded query with no tenant set.
        rows = await conn.fetch("SELECT * FROM patients")

        print(f"\n  app.current_tenant_id = '' (unset — simulates forgotten middleware)")
        print(f"  Query:         SELECT * FROM patients")
        print(f"  Rows returned: {len(rows)}")

        if len(rows) == 0:
            print("  ✓ Fail closed — NULL context matches no rows, not ALL rows")
            print("    (app.current_tenant() returned NULL → NULL ≠ any tenant_id)")
        else:
            # This branch should never execute with correct RLS in place.
            print(f"  ✗ LEAK — {len(rows)} rows returned with no tenant set!")


# ------------------------------------------------------------------
# Entry point
# ------------------------------------------------------------------
async def main():
    # Connect as aria_app — the same least-privilege role the API uses.
    # This role has no BYPASSRLS and is not the table owner, so it cannot
    # escape the RLS policy no matter what queries it runs.
    conn = await asyncpg.connect(
        host=PG_HOST, port=PG_PORT,
        user=PG_USER, password=PG_PASS,
        database=PG_DB,
    )
    print(f"Connected as '{PG_USER}' to {PG_HOST}:{PG_PORT}/{PG_DB}\n")

    await case1_select_no_where(conn)
    await case2_insert_missing_tenant_id(conn)
    await case3_no_tenant_context(conn)

    await conn.close()


asyncio.run(main())
