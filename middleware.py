from uuid import UUID, uuid4

from fastapi import Depends, HTTPException, Request
from sqlalchemy import select

from tenant_context import TenantContext, set_tenant_context, reset_tenant_context
from db import AsyncGlobalSession
from models import TenantDirectory
from auth import verify_jwt


async def bind_tenant(claims: dict = Depends(verify_jwt)):
    """FastAPI dependency for REST endpoints. Reads tenant_id from the verified
    JWT — a signed claim the client cannot tamper with — and binds it for the
    lifetime of the request.

    Usage:
        @router.get("/patients", dependencies=[Depends(bind_tenant)])
    """
    tenant_id = claims.get("tenant_id")
    if not tenant_id:
        raise HTTPException(status_code=403, detail="no_tenant_claim")

    token = set_tenant_context(
        TenantContext(
            tenant_id=UUID(tenant_id),
            actor_id=claims.get("sub"),
            request_id=str(uuid4()),
        )
    )
    try:
        yield
    finally:
        reset_tenant_context(token)


async def resolve_tenant_from_number(to_number: str):
    """The one lookup that runs BEFORE any tenant context exists. Uses
    AsyncGlobalSession — this table holds no PHI and must be queryable
    without a badge, since it's how the badge gets issued."""
    async with AsyncGlobalSession() as session:
        result = await session.execute(
            select(TenantDirectory).where(TenantDirectory.phone == to_number)
        )
        return result.scalar_one_or_none()


async def bind_tenant_from_twilio(request: Request):
    """Use inside the Twilio webhook handler, AFTER signature validation.
    Resolves tenant from the dialed number (immutable call metadata) and
    binds context. Caller must call reset_tenant_context(token) in a finally."""
    form = await request.form()
    to_number = form.get("To")
    tenant = await resolve_tenant_from_number(to_number)
    if tenant is None:
        return None, None

    token = set_tenant_context(
        TenantContext(tenant_id=tenant.tenant_id, request_id=str(uuid4()))
    )
    return tenant, token
