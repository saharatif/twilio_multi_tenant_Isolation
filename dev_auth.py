"""
Dev-only auth: reads tenant identity from X-Tenant-ID header instead of a
signed JWT. Never use this in production — there is no signature validation.
"""
from fastapi import HTTPException, Request


async def verify_dev(request: Request) -> dict:
    tenant_id = request.headers.get("X-Tenant-ID")
    if not tenant_id:
        raise HTTPException(
            status_code=401,
            detail="missing X-Tenant-ID header (dev auth: pass a UUID here)",
        )
    return {"tenant_id": tenant_id, "sub": "dev-user"}
