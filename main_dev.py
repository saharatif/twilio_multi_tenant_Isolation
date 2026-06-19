"""
Dev mockup — Postgres + RLS only. No Twilio, no ArangoDB, no JWT.
Tenant identity comes from the X-Tenant-ID request header.

    uvicorn main_dev:app --reload
"""
from uuid import UUID, uuid4

from fastapi import FastAPI, Depends, HTTPException
from sqlalchemy import select

from dev_auth import verify_dev
from tenant_context import TenantContext, set_tenant_context, reset_tenant_context
from db import tenant_session, AsyncGlobalSession
from models import Patient, Appointment, TenantDirectory

app = FastAPI(
    title="Aria Multi-Tenant API (dev — Postgres only)",
    description="Full RLS isolation, no Twilio or ArangoDB required.",
)


# ------------------------------------------------------------------
# Dev bind_tenant: same contract as the real one, but uses X-Tenant-ID
# instead of a signed JWT.
# ------------------------------------------------------------------

async def bind_tenant(claims: dict = Depends(verify_dev)):
    token = set_tenant_context(
        TenantContext(
            tenant_id=UUID(claims["tenant_id"]),
            actor_id=claims.get("sub"),
            request_id=str(uuid4()),
        )
    )
    try:
        yield
    finally:
        reset_tenant_context(token)


# ------------------------------------------------------------------
# Admin: provision a tenant (register phone → tenant mapping)
# ------------------------------------------------------------------

@app.post("/admin/tenants", tags=["admin"])
async def provision_tenant(body: dict):
    """Register a UUID tenant. No auth required in dev mode.

    Body: {"tenant_id": "<uuid>", "phone": "+15551234567"}
    The phone field is optional — only needed for the Twilio flow.
    """
    async with AsyncGlobalSession() as session:
        async with session.begin():
            entry = TenantDirectory(
                phone=body.get("phone", f"dev-{body['tenant_id']}"),
                tenant_id=UUID(body["tenant_id"]),
            )
            session.add(entry)
    return {"status": "provisioned", "tenant_id": body["tenant_id"]}


@app.get("/admin/tenants", tags=["admin"])
async def list_tenants():
    """List all registered tenants."""
    async with AsyncGlobalSession() as session:
        result = await session.execute(select(TenantDirectory))
        rows = result.scalars().all()
    return [{"phone": r.phone, "tenant_id": str(r.tenant_id)} for r in rows]


# ------------------------------------------------------------------
# Patients — all scoped by RLS; X-Tenant-ID header selects the tenant
# ------------------------------------------------------------------

@app.get("/patients", tags=["patients"], dependencies=[Depends(bind_tenant)])
async def list_patients():
    """RLS silently scopes this to the tenant in X-Tenant-ID."""
    async with tenant_session() as session:
        result = await session.execute(select(Patient))
        patients = result.scalars().all()
    return [_patient_dict(p) for p in patients]


@app.get("/patients/{patient_id}", tags=["patients"], dependencies=[Depends(bind_tenant)])
async def get_patient(patient_id: str):
    """Tenant A asking for tenant B's patient_id gets 404, not B's data."""
    async with tenant_session() as session:
        result = await session.execute(
            select(Patient).where(Patient.id == UUID(patient_id))
        )
        patient = result.scalar_one_or_none()
    if patient is None:
        raise HTTPException(status_code=404, detail="not_found")
    return _patient_dict(patient)


@app.post("/patients", tags=["patients"], dependencies=[Depends(bind_tenant)])
async def create_patient(body: dict):
    """tenant_id auto-fills from the RLS session if omitted in the body."""
    async with tenant_session() as session:
        patient = Patient(
            last_name=body["last_name"],
            first_name=body["first_name"],
            date_of_birth=body.get("date_of_birth"),
        )
        session.add(patient)
        await session.flush()
        await session.refresh(patient)
    return _patient_dict(patient)


@app.delete("/patients/{patient_id}", tags=["patients"], dependencies=[Depends(bind_tenant)])
async def delete_patient(patient_id: str):
    """RLS means a tenant can only delete their own rows."""
    async with tenant_session() as session:
        result = await session.execute(
            select(Patient).where(Patient.id == UUID(patient_id))
        )
        patient = result.scalar_one_or_none()
        if patient is None:
            raise HTTPException(status_code=404, detail="not_found")
        await session.delete(patient)
    return {"deleted": patient_id}


# ------------------------------------------------------------------
# Appointments
# ------------------------------------------------------------------

@app.get("/appointments", tags=["appointments"], dependencies=[Depends(bind_tenant)])
async def list_appointments():
    async with tenant_session() as session:
        result = await session.execute(select(Appointment))
        appts = result.scalars().all()
    return [_appt_dict(a) for a in appts]


@app.post("/appointments", tags=["appointments"], dependencies=[Depends(bind_tenant)])
async def create_appointment(body: dict):
    async with tenant_session() as session:
        appt = Appointment(
            patient_id=UUID(body["patient_id"]),
            scheduled_at=body["scheduled_at"],
        )
        session.add(appt)
        await session.flush()
        await session.refresh(appt)
    return _appt_dict(appt)


# ------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------

def _patient_dict(p: Patient) -> dict:
    return {
        "id": str(p.id),
        "tenant_id": str(p.tenant_id),
        "last_name": p.last_name,
        "first_name": p.first_name,
        "date_of_birth": p.date_of_birth,
    }


def _appt_dict(a: Appointment) -> dict:
    return {
        "id": str(a.id),
        "tenant_id": str(a.tenant_id),
        "patient_id": str(a.patient_id),
        "scheduled_at": a.scheduled_at,
    }
