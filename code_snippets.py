## Code snippets Only

## Question 1 : How do you prevent a bug in the application code from leaking data across tenants?
## Postgres Row-Level Security in rls.sql is the database-level backstop. The snippet below shows the pattern: a session-local function app.current_tenant() reads the tenant_id set by the application and a policy on new_patients restricts every SELECT/INSERT/UPDATE to rows matching that value.
##rls.sql##

"""
CREATE FUNCTION app.current_tenant() RETURNS uuid AS $$
SELECT NULLIF(current_setting('app.current_tenant_id', true), '')::uuid;
$$ LANGUAGE sql STABLE;

ALTER TABLE new_patients FORCE ROW LEVEL SECURITY;
CREATE POLICY ON new_patients FOR ALL
USING(tenant_id = app.current_tenant())
WITH CHECK(tenant_id = app.current_tenant());
"""


## Question 2 : If we have an INSERT which does not have tenant_id in the application code, how do we ensure it is filled in correctly?
## Two complementary guards: (1) TenantContext in tenant_context.py holds the current tenant_id for the request lifetime via a ContextVar; (2) the ORM column uses server_default=text("app.current_tenant()") so Postgres fills in tenant_id from the session-local value even if application code omits it entirely.
##tenant_context.py##
from contextvars import ContextVar
from dataclasses import dataclass

@dataclass(frozen=True)
class TenantContext:
    tenant_id: str

_ctx: ContextVar["TenantContext | None"] = ContextVar("tenant_context",default=None)
def get_tenant_context()-> TenantContext:
    ctx=_ctx.get()
    if ctx is None :
        raise RuntimeError("No tenant context bound to this execution path")
    return ctx
## Description of tenant_id in the sql table which can never be empty in models.py
###model.py###
from sqlalchemy.orm import mapped_column
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy import text
tenant_id = mapped_column(UUID, server_default = text("app.current_tenant()"), nullable = False)




## Question 3: A new engineer joins and writes a new endpoint. Even if they forget to add a WHERE tenant_id = ... filter, isolation still holds because a SQLAlchemy event listener in db.py fires on every transaction begin and executes SET LOCAL app.current_tenant_id = '<id>'. SET LOCAL is transaction-scoped so it cannot leak across pooled connections (RDS Proxy safe). If no tenant context is bound at all, the listener raises TenantContextError immediately — there is no silent unscoped path. NOTE: the snippet below attaches to the engine "connect" event (fires once per connection, not per transaction) which is incorrect for pooled connections; the real db.py must use a session begin event with SET LOCAL instead.
##db.py##
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.orm import Session as TenantSyncSession  # in production: from db import TenantSyncSession
from sqlalchemy import event, text

engine = create_async_engine("postgresql+asyncpg://user:password@host/patient_db", echo=True)

@event.listens_for(TenantSyncSession, "after_begin")
def enforce_tenant_isolation(session, transaction, connection):
    ctx = get_tenant_context()
    connection.execute(text("SET LOCAL app.current_tenant_id = :tid"), {"tid": str(ctx.tenant_id)})




## Question 4 : End-to-end workflow for an inbound Twilio call (all four isolation layers in sequence):

"""
1. Twilio calls the number say +1-800-555-1234
2. resolve_tenant_from_number extracts the number and looks up the tenant_id in the TenantDirectory table.
3. If tenant_id is found then tenant context is set using the bind_tenant_from_twilio function.
4. ContextVars stores the tenant_id in the context for the duration of the request.
5. The event listener on the database connection sets the current_tenant_id in the database session. SET app.current_tenant_id = 'tenant_id' is executed on the database connection.
6. RLS in Aurora PastgreSQL ensures that any queries executed in this session will only return rows where tenant_id matches the current_tenant_id.
7. If the INSERT statement does not have tenant_id in the application code, the server_default in the models.py will ensure that the tenant_id is filled in correctly using the app.current_tenant() function.

"""


## Specifically from Twilio, we can use the bind_tenant_from_twilio function to resolve the tenant from the dialed number and bind the context. This ensures that the tenant_id is always set correctly and that no data leaks across tenants.
## I am not doing that here because I would like to keep the code generic and not specific to twilio but here are the functions:
##middleware.py##
from fastapi import Request
async def resolve_tenant_from_number(to_number: str):
    """The one lookup that runs BEFORE any tenant context exists. Uses
    AsyncGlobalSession — this table holds no PHI and must be queryable
    without a badge, since it's how the badge gets issued."""
    pass
    
async def bind_tenant_from_twilio(request: Request):
    """Use inside the middleware.py, AFTER signature JWT validation.
    Resolves tenant from the dialed number using the immutable metadata and
    binds context. Caller must call reset_tenant_context(token) in a finally."""
    resolve_tenant_from_number()
    set_tenant_context() ## From tenant_context.py
    reset_tenant_context() ## From tenant_context.py
    pass