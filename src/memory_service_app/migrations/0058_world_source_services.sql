-- A bounded source service reuses source selections/imports; it is not a general writer.
CREATE TABLE gov_world_source_services (
    scope_id uuid NOT NULL,
    principal_id uuid NOT NULL,
    version integer NOT NULL CHECK (version >= 1),
    selection_id uuid NOT NULL,
    selection_version integer NOT NULL CHECK (selection_version >= 1),
    enabled boolean NOT NULL,
    valid_until timestamptz NOT NULL,
    reviewer_id uuid NOT NULL,
    maintainer_id uuid NOT NULL,
    reason text NOT NULL CHECK (length(btrim(reason)) > 0),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (scope_id, principal_id, version),
    FOREIGN KEY (scope_id, principal_id) REFERENCES gov_principals(scope_id, principal_id),
    FOREIGN KEY (scope_id, reviewer_id) REFERENCES gov_principals(scope_id, principal_id),
    FOREIGN KEY (scope_id, maintainer_id) REFERENCES gov_principals(scope_id, principal_id),
    FOREIGN KEY (scope_id, principal_id, selection_id, selection_version)
        REFERENCES gov_world_app_source_selections(scope_id, principal_id, selection_id, version)
);
CREATE TRIGGER gov_world_source_services_append_only BEFORE UPDATE OR DELETE
    ON gov_world_source_services FOR EACH ROW EXECUTE FUNCTION gov_reject_mutation();
ALTER TABLE gov_world_source_services ENABLE ROW LEVEL SECURITY;
ALTER TABLE gov_world_source_services FORCE ROW LEVEL SECURITY;
CREATE POLICY gov_world_source_services_scope ON gov_world_source_services
    USING (gov_scope_matches(scope_id) OR gov_control_plane_on())
    WITH CHECK (gov_control_plane_on());

DO $grants$
DECLARE grantee_name text;
BEGIN
    FOR grantee_name IN
        SELECT DISTINCT grantee FROM information_schema.role_table_grants
        WHERE table_schema='public' AND table_name='gov_protocol_control_events' AND privilege_type='SELECT'
          AND grantee<>CURRENT_USER AND grantee<>'PUBLIC'
    LOOP
        EXECUTE format('GRANT SELECT ON gov_world_source_services TO %I', grantee_name);
    END LOOP;
END
$grants$;
