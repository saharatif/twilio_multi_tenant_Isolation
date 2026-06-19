from fastapi import FastAPI, Depends
from sqlalchemy import select

from db import tenant_session, AsyncGlobalSession
from models import Patient, TenantDirectory
from middleware import bind_tenant
from twilio_webhook import router as twilio_router

app = FastAPI(title="Aria Multi-Tenant API")

app.include_router(twilio_router)


# ------------------------------------------------------------------
# Example REST endpoints — all guarded by bind_tenant dependency
# ------------------------------------------------------------------

@app.get("/patients", dependencies=[Depends(bind_tenant)])
async def list_patients():
    """Returns only the calling tenant's patients — RLS does the scoping."""
    async with tenant_session() as session:
        result = await session.execute(select(Patient))
        patients = result.scalars().all()
    return [
        {
            "id": str(p.id),
            "tenant_id": str(p.tenant_id),
            "last_name": p.last_name,
            "first_name": p.first_name,
            "date_of_birth": p.date_of_birth,
        }
        for p in patients
    ]


@app.get("/patients/{patient_id}", dependencies=[Depends(bind_tenant)])
async def get_patient(patient_id: str):
    """RLS means a tenant A token asking for tenant B's patient_id
    gets a 404, never tenant B's data."""
    from uuid import UUID
    from fastapi import HTTPException

    async with tenant_session() as session:
        result = await session.execute(
            select(Patient).where(Patient.id == UUID(patient_id))
        )
        patient = result.scalar_one_or_none()

    if patient is None:
        raise HTTPException(status_code=404, detail="not_found")

    return {
        "id": str(patient.id),
        "tenant_id": str(patient.tenant_id),
        "last_name": patient.last_name,
        "first_name": patient.first_name,
        "date_of_birth": patient.date_of_birth,
    }


@app.post("/patients", dependencies=[Depends(bind_tenant)])
async def create_patient(body: dict):
    """tenant_id auto-fills from the session setting if omitted."""
    async with tenant_session() as session:
        patient = Patient(
            last_name=body["last_name"],
            first_name=body["first_name"],
            date_of_birth=body.get("date_of_birth"),
        )
        session.add(patient)
        await session.flush()
        await session.refresh(patient)

    return {"id": str(patient.id), "tenant_id": str(patient.tenant_id)}


# ------------------------------------------------------------------
# Admin: provision a new tenant (system-level, not guarded by bind_tenant)
# ------------------------------------------------------------------

@app.post("/admin/tenants", include_in_schema=False)
async def provision_tenant(body: dict):
    """Register a phone number → tenant mapping. In production this would
    require admin JWT verification; omitted here for the mockup."""
    from uuid import UUID
    async with AsyncGlobalSession() as session:
        async with session.begin():
            entry = TenantDirectory(
                phone=body["phone"],
                tenant_id=UUID(body["tenant_id"]),
            )
            session.add(entry)
    return {"status": "provisioned"}
