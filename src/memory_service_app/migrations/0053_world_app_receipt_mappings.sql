-- Purpose-limited proof of a new component mapping, recorded with its actual receipt.
CREATE TABLE gov_world_app_receipt_mappings (
    scope_id uuid NOT NULL,
    receipt_id uuid PRIMARY KEY,
    mapping_digest text NOT NULL CHECK (mapping_digest ~ '^[0-9a-f]{64}$'),
    FOREIGN KEY (scope_id, receipt_id) REFERENCES gov_action_receipts (scope_id, receipt_id)
);
CREATE TRIGGER gov_world_app_receipt_mappings_append_only BEFORE UPDATE OR DELETE
    ON gov_world_app_receipt_mappings FOR EACH ROW EXECUTE FUNCTION gov_reject_mutation();
ALTER TABLE gov_world_app_receipt_mappings ENABLE ROW LEVEL SECURITY;
ALTER TABLE gov_world_app_receipt_mappings FORCE ROW LEVEL SECURITY;
CREATE POLICY gov_world_app_receipt_mappings_scope ON gov_world_app_receipt_mappings
    USING (gov_scope_matches(scope_id));

DO $grants$
DECLARE grantee_name text;
BEGIN
    FOR grantee_name IN
        SELECT DISTINCT grantee FROM information_schema.role_table_grants
        WHERE table_schema='public' AND table_name='gov_object_revisions' AND privilege_type='SELECT'
          AND grantee<>CURRENT_USER AND grantee<>'PUBLIC'
    LOOP
        EXECUTE format('GRANT SELECT ON gov_world_app_receipt_mappings TO %I', grantee_name);
        IF EXISTS (SELECT 1 FROM information_schema.role_table_grants
                   WHERE table_schema='public' AND table_name='gov_object_revisions'
                     AND grantee=grantee_name AND privilege_type='INSERT') THEN
            EXECUTE format('GRANT INSERT ON gov_world_app_receipt_mappings TO %I', grantee_name);
        END IF;
    END LOOP;
END
$grants$;
