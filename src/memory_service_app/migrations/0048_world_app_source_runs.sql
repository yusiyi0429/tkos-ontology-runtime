-- Operational source observations are private to the existing person and scope.
CREATE TABLE gov_world_app_source_runs (
    scope_id uuid NOT NULL,
    principal_id uuid NOT NULL,
    run_id uuid NOT NULL,
    selection_id uuid NOT NULL,
    selection_version integer NOT NULL,
    request_key text NOT NULL CHECK (length(request_key) BETWEEN 16 AND 128),
    report_hash text NOT NULL CHECK (report_hash ~ '^[0-9a-f]{64}$'),
    payload jsonb NOT NULL CHECK (jsonb_typeof(payload) = 'object'),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (scope_id, principal_id, run_id),
    UNIQUE (scope_id, principal_id, request_key),
    FOREIGN KEY (scope_id, principal_id, selection_id, selection_version)
        REFERENCES gov_world_app_source_selections(scope_id, principal_id, selection_id, version)
);
CREATE INDEX gov_world_app_source_runs_selection
    ON gov_world_app_source_runs(scope_id, principal_id, selection_id, recorded_at DESC);
CREATE TRIGGER gov_world_app_source_runs_append_only BEFORE UPDATE OR DELETE
    ON gov_world_app_source_runs FOR EACH ROW EXECUTE FUNCTION gov_reject_mutation();
ALTER TABLE gov_world_app_source_runs ENABLE ROW LEVEL SECURITY;
ALTER TABLE gov_world_app_source_runs FORCE ROW LEVEL SECURITY;
CREATE POLICY gov_world_app_source_runs_owner ON gov_world_app_source_runs
    USING (gov_control_plane_on() OR (
        gov_scope_matches(scope_id) AND EXISTS (
            SELECT 1 FROM gov_credentials c WHERE c.scope_id=gov_world_app_source_runs.scope_id
              AND c.principal_id=gov_world_app_source_runs.principal_id
              AND gov_credential_matches(c.credential_digest) AND c.revoked_at IS NULL
              AND (c.expires_at IS NULL OR c.expires_at>clock_timestamp())
        )));
DO $grants$
DECLARE grantee_name text;
BEGIN
    FOR grantee_name IN
        SELECT DISTINCT grantee FROM information_schema.role_table_grants
        WHERE table_schema='public' AND table_name='gov_world_app_source_imports' AND privilege_type='SELECT'
          AND grantee<>CURRENT_USER AND grantee<>'PUBLIC'
    LOOP
        EXECUTE format('GRANT SELECT ON gov_world_app_source_runs TO %I', grantee_name);
        IF EXISTS (SELECT 1 FROM information_schema.role_table_grants
                   WHERE table_schema='public' AND table_name='gov_world_app_source_imports'
                     AND grantee=grantee_name AND privilege_type='INSERT') THEN
            EXECUTE format('GRANT INSERT ON gov_world_app_source_runs TO %I', grantee_name);
        END IF;
    END LOOP;
END
$grants$;
