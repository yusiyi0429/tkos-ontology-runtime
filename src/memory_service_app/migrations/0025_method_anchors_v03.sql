DO $$
DECLARE old_definition text;
BEGIN
 SELECT pg_get_constraintdef(oid) INTO old_definition FROM pg_constraint
 WHERE conrelid='gov_objects'::regclass AND conname='ck_gov_object_type';
 IF old_definition IS NULL THEN RAISE EXCEPTION 'expected object constraint'; END IF;
 ALTER TABLE gov_objects DROP CONSTRAINT ck_gov_object_type;
 EXECUTE 'ALTER TABLE gov_objects ADD CONSTRAINT ck_gov_object_type CHECK (' || substring(old_definition from 7) || ' OR object_type IN (''StrategicArchitecture'',''OperatingState'',''OperatingProblem''))';
END $$;
CREATE TABLE gov_method_state_keys (
 scope_id uuid NOT NULL, subject_id uuid NOT NULL, outcome_id text NOT NULL,
 as_of timestamptz NOT NULL, state_id uuid NOT NULL,
 PRIMARY KEY(scope_id,subject_id,outcome_id,as_of), UNIQUE(scope_id,state_id),
 FOREIGN KEY(scope_id,subject_id) REFERENCES gov_objects(scope_id,object_id),
 FOREIGN KEY(scope_id,state_id) REFERENCES gov_objects(scope_id,object_id)
);
CREATE TABLE gov_method_problem_keys (
 scope_id uuid NOT NULL, subject_id uuid NOT NULL, outcome_id text NOT NULL,
 question_hash text NOT NULL, problem_id uuid NOT NULL,
 PRIMARY KEY(scope_id,subject_id,outcome_id,question_hash), UNIQUE(scope_id,problem_id),
 FOREIGN KEY(scope_id,subject_id) REFERENCES gov_objects(scope_id,object_id),
 FOREIGN KEY(scope_id,problem_id) REFERENCES gov_objects(scope_id,object_id)
);
ALTER TABLE gov_method_state_keys ENABLE ROW LEVEL SECURITY;
ALTER TABLE gov_method_state_keys FORCE ROW LEVEL SECURITY;
CREATE POLICY scope_fence ON gov_method_state_keys USING (gov_scope_matches(scope_id) OR gov_control_plane_on()) WITH CHECK (gov_scope_matches(scope_id) OR gov_control_plane_on());
CREATE TRIGGER write_capability BEFORE INSERT ON gov_method_state_keys FOR EACH ROW EXECUTE FUNCTION gov_require_runtime_capability();
CREATE TRIGGER reject_mutation BEFORE UPDATE OR DELETE ON gov_method_state_keys FOR EACH ROW EXECUTE FUNCTION gov_reject_mutation();
ALTER TABLE gov_method_problem_keys ENABLE ROW LEVEL SECURITY;
ALTER TABLE gov_method_problem_keys FORCE ROW LEVEL SECURITY;
CREATE POLICY scope_fence ON gov_method_problem_keys USING (gov_scope_matches(scope_id) OR gov_control_plane_on()) WITH CHECK (gov_scope_matches(scope_id) OR gov_control_plane_on());
CREATE TRIGGER write_capability BEFORE INSERT ON gov_method_problem_keys FOR EACH ROW EXECUTE FUNCTION gov_require_runtime_capability();
CREATE TRIGGER reject_mutation BEFORE UPDATE OR DELETE ON gov_method_problem_keys FOR EACH ROW EXECUTE FUNCTION gov_reject_mutation();

-- Preserve prior binding contracts; explicitly support the frozen 0.2 contract.
CREATE OR REPLACE FUNCTION gov_binding_insert_gate()
RETURNS trigger
LANGUAGE plpgsql
AS $gov_binding_insert_gate$
DECLARE
    prow record;
BEGIN
    IF NEW.binding_version <> 1 THEN
        IF gov_control_plane_on() IS NOT TRUE THEN
            RAISE EXCEPTION 'rebinding (binding_version>1) requires the control plane'
                USING ERRCODE = '55000';
        END IF;
    ELSIF EXISTS (
        SELECT 1 FROM gov_object_protocol_bindings b
         WHERE b.scope_id = NEW.scope_id AND b.object_id = NEW.object_id
    ) THEN
        RAISE EXCEPTION 'object % already has a protocol binding; rebinding requires the control plane', NEW.object_id
            USING ERRCODE = '55000';
    END IF;
    SELECT p.schema_version, p.content INTO prow
      FROM gov_method_profile_revisions p
     WHERE p.scope_id = NEW.scope_id
       AND p.profile_id = NEW.profile_id
       AND p.revision = NEW.profile_revision
       AND p.canonical_hash = NEW.profile_canonical_hash;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'bound method profile % revision % hash % is not installed in this scope',
            NEW.profile_id, NEW.profile_revision, NEW.profile_canonical_hash
            USING ERRCODE = '23514';
    END IF;
    IF NEW.protocol_id = 'world.legacy-governed' AND NEW.contract_version = 'world.governed/v0.2' THEN
        -- IS NOT TRUE: any NULL operand (defensive; these columns are NOT
        -- NULL) must reject, never skip the guard (B08).
        IF (NEW.profile_id = 'urn:world:legacy:governed-v0.2'
                AND NEW.profile_revision = '0.2.0'
                AND NEW.profile_canonical_hash = 'b3e1d8eab1094ba24f22578f61a893ac4f8d50e90c048b09f9addf0ee196eac8'
                AND prow.schema_version = 'world.legacy-interpretation-record/0.2') IS NOT TRUE THEN
            RAISE EXCEPTION 'legacy protocol bindings require the pinned legacy interpretation record'
                USING ERRCODE = '23514';
        END IF;
    ELSIF NEW.protocol_id = 'world.contract-a' AND NEW.contract_version = 'world.contract-a/0.1' THEN
        -- IS NOT TRUE: a missing/JSON-null action_contract_ref field yields
        -- SQL NULL and must reject, never skip the guard (B08).
        IF (prow.schema_version = 'world.profile-core/0.1'
                AND prow.content->'action_contract_ref'->>'contract_id' = 'world.contract-a'
                AND prow.content->'action_contract_ref'->>'revision' = '0.1'
                AND prow.content->'action_contract_ref'->>'content_sha256'
                    = 'b5d4cc0f0f79adc33749dcf4b0ba63a7673c2bbbe6643e0512a1361d8677dd89') IS NOT TRUE THEN
            RAISE EXCEPTION 'contract-a bindings require a ProfileCore bound to the exact main contract bytes'
                USING ERRCODE = '23514';
        END IF;
    ELSIF NEW.protocol_id = 'world.method' AND NEW.contract_version = 'world.method/0.1' THEN
        IF (prow.schema_version = 'world.method-profile/0.1'
            AND prow.content->'action_contract_ref'->>'contract_id' = 'world.method'
            AND prow.content->'action_contract_ref'->>'revision' = '0.1'
            AND prow.content->'action_contract_ref'->>'content_sha256' = '31429aa8792270c4a864f0a989aec01a01583cd8b26ee6f44da867e9d2f53987'
            AND prow.content->>'m1a_source_revision' = '21'
            AND prow.content->>'m1b_source_revision' = '837') IS NOT TRUE THEN
            RAISE EXCEPTION 'method bindings require the independently frozen Method profile' USING ERRCODE='23514';
        END IF;
    ELSIF NEW.protocol_id = 'world.method' AND NEW.contract_version = 'world.method/0.2' THEN
        IF (prow.schema_version = 'world.method-profile/0.2'
            AND prow.content->'action_contract_ref'->>'contract_id' = 'world.method'
            AND prow.content->'action_contract_ref'->>'revision' = '0.2'
            AND prow.content->'action_contract_ref'->>'content_sha256' = '58979499345d9856ae58aecc4f03ffb9f0a870945075b56a79da9442e36bfd9f') IS NOT TRUE THEN
            RAISE EXCEPTION 'method 0.2 requires its exact lifecycle contract' USING ERRCODE='23514';
        END IF;
    ELSIF NEW.protocol_id = 'world.method' AND NEW.contract_version = 'world.method/0.3' THEN
        IF (prow.schema_version = 'world.method-profile/0.3'
            AND prow.content->'action_contract_ref'->>'contract_id' = 'world.method'
            AND prow.content->'action_contract_ref'->>'revision' = '0.3'
            AND prow.content->'action_contract_ref'->>'content_sha256' = '5a1f5f97f02ada857c1550fd3353273c1806963f2d974125d34f5a14ce0701dc') IS NOT TRUE THEN
            RAISE EXCEPTION 'method 0.3 requires its exact Anchor contract' USING ERRCODE='23514';
        END IF;
    ELSE
        RAISE EXCEPTION 'protocol % contract version % is not implemented by this schema',
            NEW.protocol_id, NEW.contract_version
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END
$gov_binding_insert_gate$;

