-- Least-privilege runtime role: can INSERT/SELECT audit_events,
-- but CANNOT UPDATE, DELETE, or DISABLE TRIGGER on audit_events.
-- Override the password in production deployments.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'reconcile_app') THEN
        CREATE ROLE reconcile_app
            LOGIN
            NOSUPERUSER
            NOCREATEDB
            NOCREATEROLE
            PASSWORD 'reconcile_app_local_dev';
    ELSE
        ALTER ROLE reconcile_app
            WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE
            PASSWORD 'reconcile_app_local_dev';
    END IF;

    EXECUTE format('GRANT CONNECT ON DATABASE %I TO reconcile_app', current_database());
END
$$;

GRANT USAGE ON SCHEMA public TO reconcile_app;

REVOKE ALL ON TABLE audit_events FROM reconcile_app;
GRANT SELECT, INSERT ON TABLE audit_events TO reconcile_app;
GRANT USAGE, SELECT ON SEQUENCE audit_events_id_seq TO reconcile_app;

GRANT SELECT, INSERT, UPDATE ON TABLE
    documents,
    document_segments,
    jobs,
    extractions,
    verifications
TO reconcile_app;

GRANT SELECT ON TABLE schema_migrations TO reconcile_app;
