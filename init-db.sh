#!/bin/bash
# Runs inside the Postgres container on first start.
# Creates the least-privilege app role that the API connects as.
# rls.sql (02-rls.sql) is applied automatically after this by Postgres init ordering.
set -e

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<-EOSQL
    DO \$\$
    BEGIN
        IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'aria_app') THEN
            CREATE ROLE aria_app WITH LOGIN PASSWORD 'aria_app_password'
                NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION;
        END IF;
    END
    \$\$;

    GRANT CONNECT ON DATABASE aria TO aria_app;
    GRANT USAGE ON SCHEMA public TO aria_app;
EOSQL
