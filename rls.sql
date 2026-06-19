-- rls.sql
-- Run ONCE by a privileged migration/owner role (NOT the app role).
-- This is the database-level backstop: it holds even if application code has a bug.

CREATE SCHEMA IF NOT EXISTS app;

-- Returns NULL when unset → NULL matches no rows → fail closed, never fail open.
-- STABLE allows Postgres to cache the result within one query.
CREATE OR REPLACE FUNCTION app.current_tenant() RETURNS uuid
LANGUAGE sql STABLE AS $$
    SELECT NULLIF(current_setting('app.current_tenant_id', true), '')::uuid
$$;

-- Explicit, audited cross-tenant escape hatch (migrations, reconciliation, support tooling).
CREATE OR REPLACE FUNCTION app.is_system() RETURNS boolean
LANGUAGE sql STABLE AS $$
    SELECT COALESCE(current_setting('app.is_system', true), 'off') = 'on'
$$;

-- -----------------------------------------------------------------------
-- patients table
-- -----------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS patients (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id   uuid NOT NULL DEFAULT app.current_tenant(),
    last_name   text NOT NULL,
    first_name  text NOT NULL,
    date_of_birth text
);

ALTER TABLE patients ENABLE ROW LEVEL SECURITY;
ALTER TABLE patients FORCE ROW LEVEL SECURITY;  -- table owner obeys it too

-- If an INSERT omits tenant_id, the database fills it in from the session
-- setting rather than leaving it blank or erroring.
ALTER TABLE patients ALTER COLUMN tenant_id SET DEFAULT app.current_tenant();

CREATE POLICY tenant_isolation ON patients
    FOR ALL
    USING  ( app.is_system() OR tenant_id = app.current_tenant() )
    WITH CHECK ( app.is_system() OR tenant_id = app.current_tenant() );

-- The app role gets ordinary DML only. No BYPASSRLS, not the table owner.
GRANT SELECT, INSERT, UPDATE, DELETE ON patients TO aria_app;

-- -----------------------------------------------------------------------
-- appointments table
-- -----------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS appointments (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id    uuid NOT NULL DEFAULT app.current_tenant(),
    patient_id   uuid NOT NULL REFERENCES patients(id),
    scheduled_at text NOT NULL
);

ALTER TABLE appointments ENABLE ROW LEVEL SECURITY;
ALTER TABLE appointments FORCE ROW LEVEL SECURITY;
ALTER TABLE appointments ALTER COLUMN tenant_id SET DEFAULT app.current_tenant();

CREATE POLICY tenant_isolation ON appointments
    FOR ALL
    USING  ( app.is_system() OR tenant_id = app.current_tenant() )
    WITH CHECK ( app.is_system() OR tenant_id = app.current_tenant() );

GRANT SELECT, INSERT, UPDATE, DELETE ON appointments TO aria_app;

-- -----------------------------------------------------------------------
-- tenant_directory — NOT RLS-protected (no PHI, must be readable without
-- any tenant context so it can bootstrap the context in the first place)
-- -----------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS tenant_directory (
    phone      text PRIMARY KEY,
    tenant_id  uuid NOT NULL
);

GRANT SELECT, INSERT, UPDATE, DELETE ON tenant_directory TO aria_app;

-- -----------------------------------------------------------------------
-- Verification queries — run after migration and periodically in production
-- -----------------------------------------------------------------------

-- Must return 'f' (false). If 't', the app role can disable RLS for itself.
-- SELECT rolbypassrls FROM pg_roles WHERE rolname = 'aria_app';

-- Must also return 'f'. Superuser bypasses RLS regardless of rolbypassrls.
-- SELECT rolsuper FROM pg_roles WHERE rolname = 'aria_app';

-- Must return 't' (true) — confirms FORCE ROW LEVEL SECURITY is active.
-- SELECT relforcerowsecurity FROM pg_class WHERE relname = 'patients';

-- Tells you whether you're relying on FORCE (if aria_app owns the table)
-- or on owner separation (if some other role owns it).
-- SELECT tableowner FROM pg_tables WHERE tablename = 'patients';
