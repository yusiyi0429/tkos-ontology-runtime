-- Source choices and processing receipts are private application workflow history.
-- They neither grant provider ACLs nor change world roles or business records.
CREATE TABLE gov_world_app_source_selections (
    scope_id uuid NOT NULL,
    principal_id uuid NOT NULL,
    selection_id uuid NOT NULL,
    version integer NOT NULL CHECK (version >= 1),
    idempotency_key text NOT NULL CHECK (length(idempotency_key) BETWEEN 16 AND 128),
    status text NOT NULL CHECK (status IN ('active', 'revoked')),
    payload jsonb NOT NULL CHECK (jsonb_typeof(payload) = 'object'),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (scope_id, principal_id, selection_id, version),
    FOREIGN KEY (scope_id, principal_id) REFERENCES gov_principals(scope_id, principal_id)
);
CREATE UNIQUE INDEX gov_world_app_source_selections_key
    ON gov_world_app_source_selections(scope_id, principal_id, idempotency_key) WHERE version = 1;
CREATE TRIGGER gov_world_app_source_selections_append_only BEFORE UPDATE OR DELETE
    ON gov_world_app_source_selections FOR EACH ROW EXECUTE FUNCTION gov_reject_mutation();

CREATE TABLE gov_world_app_source_imports (
    scope_id uuid NOT NULL,
    principal_id uuid NOT NULL,
    import_id uuid NOT NULL,
    version integer NOT NULL CHECK (version >= 1),
    idempotency_key text NOT NULL CHECK (length(idempotency_key) BETWEEN 16 AND 128),
    selection_id uuid NOT NULL,
    selection_version integer NOT NULL,
    source_item_id text NOT NULL CHECK (length(source_item_id) BETWEEN 1 AND 200),
    source_version text NOT NULL CHECK (length(source_version) BETWEEN 1 AND 200),
    source_hash text NOT NULL CHECK (source_hash ~ '^[0-9a-f]{64}$'),
    status text NOT NULL CHECK (status IN (
        'received', 'event_prepared', 'event_recorded', 'task_prepared',
        'state_submitting', 'completed', 'pending', 'blocked', 'committed_unverified', 'empty'
    )),
    event_action_key text,
    managed_action_key text,
    source_event_id uuid,
    payload jsonb NOT NULL CHECK (jsonb_typeof(payload) = 'object'),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (scope_id, principal_id, import_id, version),
    FOREIGN KEY (scope_id, principal_id, selection_id, selection_version)
        REFERENCES gov_world_app_source_selections(scope_id, principal_id, selection_id, version),
    CHECK (event_action_key IS NULL OR length(event_action_key) BETWEEN 16 AND 128),
    CHECK (managed_action_key IS NULL OR length(managed_action_key) BETWEEN 16 AND 128)
);
CREATE UNIQUE INDEX gov_world_app_source_imports_key
    ON gov_world_app_source_imports(scope_id, principal_id, idempotency_key) WHERE version = 1;
CREATE INDEX gov_world_app_source_imports_action
    ON gov_world_app_source_imports(scope_id, principal_id, managed_action_key, version DESC)
    WHERE managed_action_key IS NOT NULL;
CREATE TRIGGER gov_world_app_source_imports_append_only BEFORE UPDATE OR DELETE
    ON gov_world_app_source_imports FOR EACH ROW EXECUTE FUNCTION gov_reject_mutation();

ALTER TABLE gov_world_app_source_selections ENABLE ROW LEVEL SECURITY;
ALTER TABLE gov_world_app_source_selections FORCE ROW LEVEL SECURITY;
ALTER TABLE gov_world_app_source_imports ENABLE ROW LEVEL SECURITY;
ALTER TABLE gov_world_app_source_imports FORCE ROW LEVEL SECURITY;

DO $policies$
DECLARE relation_name text;
BEGIN
    FOREACH relation_name IN ARRAY ARRAY['gov_world_app_source_selections', 'gov_world_app_source_imports']
    LOOP
        EXECUTE format('CREATE POLICY %I ON %I USING (gov_control_plane_on() OR (
            gov_scope_matches(scope_id) AND EXISTS (
                SELECT 1 FROM gov_credentials c WHERE c.scope_id=%I.scope_id
                  AND c.principal_id=%I.principal_id AND gov_credential_matches(c.credential_digest)
                  AND c.revoked_at IS NULL AND (c.expires_at IS NULL OR c.expires_at>clock_timestamp())
            )))', relation_name || '_owner', relation_name, relation_name, relation_name);
    END LOOP;
END
$policies$;

-- Reuse the existing reader/writer split, without granting roles or broadening SQL capabilities.
DO $grants$
DECLARE grantee_name text; relation_name text;
BEGIN
    FOR grantee_name IN
        SELECT DISTINCT grantee FROM information_schema.role_table_grants
        WHERE table_schema='public' AND table_name='gov_object_revisions' AND privilege_type='SELECT'
          AND grantee<>CURRENT_USER AND grantee<>'PUBLIC'
    LOOP
        FOREACH relation_name IN ARRAY ARRAY['gov_world_app_source_selections', 'gov_world_app_source_imports']
        LOOP
            EXECUTE format('GRANT SELECT ON %I TO %I', relation_name, grantee_name);
            IF EXISTS (SELECT 1 FROM information_schema.role_table_grants
                       WHERE table_schema='public' AND table_name='gov_object_revisions'
                         AND grantee=grantee_name AND privilege_type='INSERT') THEN
                EXECUTE format('GRANT INSERT ON %I TO %I', relation_name, grantee_name);
            END IF;
        END LOOP;
    END LOOP;
END
$grants$;
