-- Application workflow history (#281), not a second store of business facts.
CREATE TABLE gov_world_app_work_items (
    scope_id uuid NOT NULL,
    principal_id uuid NOT NULL,
    item_id uuid NOT NULL,
    version integer NOT NULL CHECK (version >= 1),
    idempotency_key text NOT NULL CHECK (length(idempotency_key) BETWEEN 16 AND 128),
    kind text NOT NULL CHECK (kind IN ('pending', 'task_request')),
    status text NOT NULL CHECK (status IN (
        'pending', 'prepared', 'confirmed', 'submitting', 'committed_unverified',
        'completed', 'rejected', 'stale', 'blocked'
    )),
    title text NOT NULL CHECK (length(title) BETWEEN 1 AND 200),
    payload jsonb NOT NULL CHECK (jsonb_typeof(payload) = 'object'),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (scope_id, principal_id, item_id, version),
    FOREIGN KEY (scope_id, principal_id) REFERENCES gov_principals(scope_id, principal_id)
);
CREATE UNIQUE INDEX gov_world_app_work_items_idempotency
    ON gov_world_app_work_items(scope_id, principal_id, idempotency_key) WHERE version = 1;
CREATE TRIGGER gov_world_app_work_items_append_only
    BEFORE UPDATE OR DELETE ON gov_world_app_work_items
    FOR EACH ROW EXECUTE FUNCTION gov_reject_mutation();

ALTER TABLE gov_world_app_work_items ENABLE ROW LEVEL SECURITY;
ALTER TABLE gov_world_app_work_items FORCE ROW LEVEL SECURITY;
CREATE POLICY gov_world_app_work_items_owner ON gov_world_app_work_items
    USING (gov_control_plane_on() OR (
        gov_scope_matches(scope_id) AND EXISTS (
            SELECT 1 FROM gov_credentials c
            WHERE c.scope_id = gov_world_app_work_items.scope_id
              AND c.principal_id = gov_world_app_work_items.principal_id
              AND gov_credential_matches(c.credential_digest)
              AND c.revoked_at IS NULL
              AND (c.expires_at IS NULL OR c.expires_at > clock_timestamp())
        )
    ));

-- Existing readers stay readers; only existing writers receive INSERT.
DO $grants$
DECLARE grantee_name text;
BEGIN
    FOR grantee_name IN
        SELECT DISTINCT grantee FROM information_schema.role_table_grants
        WHERE table_schema = 'public' AND table_name = 'gov_object_revisions'
          AND privilege_type = 'SELECT' AND grantee <> CURRENT_USER AND grantee <> 'PUBLIC'
    LOOP
        EXECUTE format('GRANT SELECT ON gov_world_app_work_items TO %I', grantee_name);
        IF EXISTS (SELECT 1 FROM information_schema.role_table_grants
                   WHERE table_schema = 'public' AND table_name = 'gov_object_revisions'
                     AND grantee = grantee_name AND privilege_type = 'INSERT') THEN
            EXECUTE format('GRANT INSERT ON gov_world_app_work_items TO %I', grantee_name);
        END IF;
    END LOOP;
END
$grants$;
