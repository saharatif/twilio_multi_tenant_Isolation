from contextvars import ContextVar, Token
from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True)
class TenantContext:
    tenant_id: UUID
    request_id: str
    actor_id: str | None = None
    is_system: bool = False


class TenantContextError(RuntimeError):
    """Raised whenever code tries to access tenant-scoped data with no
    tenant context bound. Always treat as a bug, never catch-and-ignore."""
    pass


_ctx: ContextVar["TenantContext | None"] = ContextVar("tenant_context", default=None)


def set_tenant_context(ctx: TenantContext) -> Token:
    return _ctx.set(ctx)


def reset_tenant_context(token: Token) -> None:
    _ctx.reset(token)


def get_tenant_context() -> TenantContext:
    ctx = _ctx.get()
    if ctx is None:
        raise TenantContextError("No tenant context bound to this execution path")
    return ctx


def try_get_tenant_context() -> "TenantContext | None":
    return _ctx.get()
