import os
from contextlib import asynccontextmanager

from sqlalchemy import event, text
from sqlalchemy.orm import Session
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

from tenant_context import try_get_tenant_context, get_tenant_context, TenantContextError

# Connects as a LEAST-PRIVILEGE role: no BYPASSRLS, not the table owner,
# no DDL. This makes the RLS backstop in rls.sql un-bypassable from app code.
engine = create_async_engine(
    "postgresql+asyncpg://{user}:{password}@{host}/{db}".format(
        user=os.environ.get("PG_APP_USER", "aria_app"),
        password=os.environ.get("PG_PASSWORD", "aria_app_password"),
        host=os.environ.get("PG_HOST", "localhost"),
        db=os.environ.get("PG_DATABASE", "aria"),
    ),
    pool_size=20,
    pool_pre_ping=True,
)


class TenantSyncSession(Session):
    """Use for ALL tenant-scoped (PHI) tables. enforce_tenant_isolation
    fires on every transaction — there is no bypass path."""
    pass


# Guarded: for patients, appointments, clinical notes, etc.
AsyncTenantSession = async_sessionmaker(
    engine,
    sync_session_class=TenantSyncSession,
    expire_on_commit=False,
)

# Unguarded: ONLY for tables readable before any tenant is known
# (e.g. the phone-number → tenant directory). Holds no PHI.
AsyncGlobalSession = async_sessionmaker(
    engine,
    expire_on_commit=False,
)


@event.listens_for(TenantSyncSession, "after_begin")
def enforce_tenant_isolation(session, transaction, connection):
    """Fires automatically at the start of every TenantSyncSession transaction.

    Sets app.current_tenant_id (or app.is_system) on the connection before
    any developer query runs, so the RLS policy in rls.sql scopes every
    query — even one with a completely omitted tenant filter.

    set_config(..., true) = SET LOCAL: transaction-scoped, safe for
    connection pooling (value cannot leak to the next logical request).
    """
    ctx = try_get_tenant_context()
    if ctx is None:
        raise TenantContextError(
            "DB transaction started with no tenant context bound. "
            "Did you forget Depends(bind_tenant) on this route?"
        )

    if ctx.is_system:
        connection.execute(text("SELECT set_config('app.is_system', 'on', true)"))
    else:
        connection.execute(
            text("SELECT set_config('app.current_tenant_id', :tid, true)"),
            {"tid": str(ctx.tenant_id)},
        )


@asynccontextmanager
async def tenant_session():
    """Opens a guarded session + transaction, commit/rollback automatically.
    Fails closed before even opening a connection if no tenant context is bound."""
    get_tenant_context()  # raises early and clearly if missing
    async with AsyncTenantSession() as session:
        async with session.begin():
            yield session
