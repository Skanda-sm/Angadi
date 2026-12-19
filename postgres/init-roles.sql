-- Separate restricted runtime role (non-superuser, NOBYPASSRLS, non-owner)
-- Run on DB initialization by POSTGRES_USER (angadi_migrator).
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'angadi_runtime') THEN
        CREATE ROLE angadi_runtime WITH LOGIN PASSWORD 'angadi_runtime_change_me'
            NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;
    END IF;
END
$$;

GRANT CONNECT ON DATABASE angadi_ledger TO angadi_runtime;
GRANT USAGE ON SCHEMA public TO angadi_runtime;

ALTER DEFAULT PRIVILEGES FOR ROLE angadi_migrator IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO angadi_runtime;
ALTER DEFAULT PRIVILEGES FOR ROLE angadi_migrator IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO angadi_runtime;
