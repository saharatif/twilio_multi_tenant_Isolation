import os

from arango import ArangoClient

from tenant_context import get_tenant_context

_client = ArangoClient(hosts=os.environ.get("ARANGO_URL", "http://localhost:8529"))
_db_cache: dict[str, object] = {}
_ARANGO_USER = os.environ.get("ARANGO_USER", "root")
_ARANGO_PASSWORD = os.environ.get("ARANGO_PASSWORD", "")


def tenant_db():
    """Returns a database handle scoped to the current tenant context.

    Isolation here is PHYSICAL (one database per tenant), not policy-based —
    ArangoDB has no RLS equivalent. A handle for tenant A's database simply
    cannot address tenant B's collections.

    python-arango is synchronous. From async code:
        db = await asyncio.to_thread(tenant_db)
        doc = await asyncio.to_thread(db.collection("call_transcripts").get, doc_id)
    asyncio.to_thread copies contextvars into the worker thread, so
    get_tenant_context() resolves correctly inside it.
    """
    ctx = get_tenant_context()
    db_name = f"tenant_{ctx.tenant_id.hex}"
    db = _db_cache.get(db_name)
    if db is None:
        db = _client.db(db_name, username=_ARANGO_USER, password=_ARANGO_PASSWORD)
        _db_cache[db_name] = db
    return db


def provision_tenant_database(tenant_id) -> None:
    """Run ONCE when a new practice is onboarded, by an admin/system job.
    Requires ArangoDB root credentials — provisioning is privileged,
    runtime access via tenant_db() is not."""
    sys_db = _client.db("_system", username=_ARANGO_USER, password=_ARANGO_PASSWORD)
    db_name = f"tenant_{tenant_id.hex}"
    if not sys_db.has_database(db_name):
        sys_db.create_database(db_name)
    db = _client.db(db_name, username=_ARANGO_USER, password=_ARANGO_PASSWORD)
    for collection_name in ("call_transcripts", "clinical_notes_graph"):
        if not db.has_collection(collection_name):
            db.create_collection(collection_name)
