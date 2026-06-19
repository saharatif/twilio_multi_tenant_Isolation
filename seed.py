"""
Seed the database with two practices and sample patients/appointments.
Run with the venv active:
    python seed.py
"""
import asyncio
import os
from uuid import UUID

from dotenv import load_dotenv

load_dotenv()

# Override host/port for seed script (asyncpg needs host and port separate)
PG_USER   = os.environ.get("PG_APP_USER", "aria_app")
PG_PASS   = os.environ.get("PG_PASSWORD", "aria_app_password")
PG_HOST   = os.environ.get("PG_HOST", "localhost:5433").split(":")[0]
PG_PORT   = int(os.environ.get("PG_HOST", "localhost:5433").split(":")[-1]) if ":" in os.environ.get("PG_HOST", "") else 5433
PG_DB     = os.environ.get("PG_DATABASE", "aria")

# Fixed UUIDs so re-runs are idempotent
TENANT_A = UUID("aaaaaaaa-0000-0000-0000-000000000001")  # Riverside Family Clinic
TENANT_B = UUID("bbbbbbbb-0000-0000-0000-000000000002")  # Lakeside Pediatrics

import asyncpg

async def set_tenant(conn, tenant_id):
    await conn.execute(
        "SELECT set_config('app.current_tenant_id', $1, true)", str(tenant_id)
    )

async def seed():
    conn = await asyncpg.connect(
        host=PG_HOST, port=PG_PORT, user=PG_USER,
        password=PG_PASS, database=PG_DB,
    )

    print(f"Connected to Postgres at {PG_HOST}:{PG_PORT}/{PG_DB} as {PG_USER}")

    # ------------------------------------------------------------------
    # tenant_directory (no RLS — readable without any context)
    # ------------------------------------------------------------------
    await conn.execute("""
        INSERT INTO tenant_directory (phone, tenant_id) VALUES
            ('+15550000001', $1),
            ('+15550000002', $2)
        ON CONFLICT (phone) DO NOTHING
    """, TENANT_A, TENANT_B)
    print("✓ tenant_directory seeded (2 practices)")

    # ------------------------------------------------------------------
    # Tenant A — Riverside Family Clinic
    # set_config(..., true) is transaction-local, so wrap in explicit tx
    # ------------------------------------------------------------------
    async with conn.transaction():
        await set_tenant(conn, TENANT_A)
        a_patients = await conn.fetch("""
            INSERT INTO patients (last_name, first_name, date_of_birth) VALUES
                ('Martinez', 'Elena',   '1985-03-12'),
                ('Johnson',  'Marcus',  '1972-07-04'),
                ('Chen',     'Linda',   '1990-11-28'),
                ('Patel',    'Rohan',   '2005-05-15'),
                ('Williams', 'Sandra',  '1965-09-30')
            ON CONFLICT DO NOTHING
            RETURNING id, last_name, first_name
        """)
        print(f"✓ Tenant A patients seeded ({len(a_patients)} rows)")

        if a_patients:
            p1, p2 = a_patients[0]["id"], a_patients[1]["id"]
            await conn.execute("""
                INSERT INTO appointments (patient_id, scheduled_at) VALUES
                    ($1, '2026-07-01 09:00'),
                    ($1, '2026-07-15 10:30'),
                    ($2, '2026-07-03 14:00')
                ON CONFLICT DO NOTHING
            """, p1, p2)
            print("✓ Tenant A appointments seeded (3 rows)")

    # ------------------------------------------------------------------
    # Tenant B — Lakeside Pediatrics
    # ------------------------------------------------------------------
    async with conn.transaction():
        await set_tenant(conn, TENANT_B)
        b_patients = await conn.fetch("""
            INSERT INTO patients (last_name, first_name, date_of_birth) VALUES
                ('Thompson', 'Aiden',   '2015-01-20'),
                ('Garcia',   'Sofia',   '2018-06-08'),
                ('Kim',      'Ethan',   '2012-03-17')
            ON CONFLICT DO NOTHING
            RETURNING id, last_name, first_name
        """)
        print(f"✓ Tenant B patients seeded ({len(b_patients)} rows)")

        if b_patients:
            await conn.execute("""
                INSERT INTO appointments (patient_id, scheduled_at) VALUES
                    ($1, '2026-07-02 11:00'),
                    ($2, '2026-07-10 09:15')
                ON CONFLICT DO NOTHING
            """, b_patients[0]["id"], b_patients[1]["id"])
            print("✓ Tenant B appointments seeded (2 rows)")

    # ------------------------------------------------------------------
    # Verify isolation: each tenant sees only their own rows
    # ------------------------------------------------------------------
    print("\n--- Isolation check ---")
    for label, tid in [("Tenant A", TENANT_A), ("Tenant B", TENANT_B)]:
        async with conn.transaction():
            await set_tenant(conn, tid)
            patients = await conn.fetch("SELECT last_name, first_name FROM patients ORDER BY last_name")
            appts    = await conn.fetch("SELECT COUNT(*) AS n FROM appointments")
        print(f"{label}: {len(patients)} patients, {appts[0]['n']} appointments")
        for p in patients:
            print(f"  · {p['first_name']} {p['last_name']}")

    await conn.close()
    print("\nDone. Run `uvicorn main_dev:app --reload` and use X-Tenant-ID header to query.")
    print(f"  Tenant A UUID: {TENANT_A}")
    print(f"  Tenant B UUID: {TENANT_B}")

asyncio.run(seed())
