-- 0035: world/0.1 commitment and confirmation gates (ticket #24).
-- The contract now states the gate parameters, that gates are signed by people
-- only, how a gated object with formal content is changed by re-running its
-- gate (the commitment carries the candidate, the accepting confirmation writes
-- it back as a new revision without an extra object.revised event), and how the
-- formal-content pointer follows a withdrawal; the registry's wording for
-- object.revised follows.  The binding gate is re-pinned to both.  No table,
-- index or grant changes: gate events already fit gov_world_events.
-- 0030-0034 remain applied history.

-- Preserve prior binding contracts; pin the current world 0.1 contract and registry.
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
        IF (NEW.profile_id = 'urn:world:legacy:governed-v0.2'
                AND NEW.profile_revision = '0.2.0'
                AND NEW.profile_canonical_hash = 'b3e1d8eab1094ba24f22578f61a893ac4f8d50e90c048b09f9addf0ee196eac8'
                AND prow.schema_version = 'world.legacy-interpretation-record/0.2') IS NOT TRUE THEN
            RAISE EXCEPTION 'legacy protocol bindings require the pinned legacy interpretation record'
                USING ERRCODE = '23514';
        END IF;
    ELSIF NEW.protocol_id = 'world.contract-a' AND NEW.contract_version = 'world.contract-a/0.1' THEN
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
    ELSIF NEW.protocol_id = 'world.method' AND NEW.contract_version = 'world.method/0.4' THEN
        IF (prow.schema_version = 'world.method-profile/0.4'
            AND prow.content->'action_contract_ref'->>'contract_id' = 'world.method'
            AND prow.content->'action_contract_ref'->>'revision' = '0.4'
            AND prow.content->'action_contract_ref'->>'content_sha256' = '8db99f91030887fa0e51409005849ddb39bf4031f4f55ccc648b496aed149ca9') IS NOT TRUE THEN
            RAISE EXCEPTION 'method 0.4 requires its exact formal-governance contract' USING ERRCODE='23514';
        END IF;
    ELSIF NEW.protocol_id = 'world.method' AND NEW.contract_version = 'world.method/0.5' THEN
        IF (prow.schema_version = 'world.method-profile/0.5'
            AND prow.content->'action_contract_ref'->>'contract_id' = 'world.method'
            AND prow.content->'action_contract_ref'->>'revision' = '0.5'
            AND prow.content->'action_contract_ref'->>'content_sha256' = 'e05fa94e78676af33c76c398faf5fa3cf9f434ea2b37dcae8589ff787119cac9'
            AND prow.content->'ontology_registry_ref'->>'registry_id' = 'world.ontology-registry'
            AND prow.content->'ontology_registry_ref'->>'revision' = '0.7.1'
            AND prow.content->'ontology_registry_ref'->>'content_sha256' = 'c520a0ade9afc77a2e0163abb498e4de5888dcfc0dcf4e8a7bb734a44e36a77d') IS NOT TRUE THEN
            RAISE EXCEPTION 'method 0.5 requires its exact ontology-alignment contract and registry' USING ERRCODE='23514';
        END IF;
    ELSIF NEW.protocol_id = 'world' AND NEW.contract_version = 'world/0.1' THEN
        IF (prow.schema_version = 'world-profile/0.1'
            AND prow.content->'action_contract_ref'->>'contract_id' = 'world'
            AND prow.content->'action_contract_ref'->>'revision' = '0.1'
            AND prow.content->'action_contract_ref'->>'content_sha256' = '75b4fa00528423b9dfbbaf9ae33daa691b35684c469bde4f7ddf1904d1e4e8fc'
            AND prow.content->'world_registry_ref'->>'registry_id' = 'world-registry'
            AND prow.content->'world_registry_ref'->>'revision' = '0.1.4'
            AND prow.content->'world_registry_ref'->>'content_sha256' = '7838b195dce252fcf812253462fb9087d91b90b508284b16694b5615412b7cd2') IS NOT TRUE THEN
            RAISE EXCEPTION 'world 0.1 requires its exact business-world contract and registry' USING ERRCODE='23514';
        END IF;
    ELSE
        RAISE EXCEPTION 'protocol % contract version % is not implemented by this schema',
            NEW.protocol_id, NEW.contract_version
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END
$gov_binding_insert_gate$;
