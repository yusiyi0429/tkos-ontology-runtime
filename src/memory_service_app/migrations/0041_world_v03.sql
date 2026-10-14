-- 0041: tkos.world/0.3 beside the frozen tkos.world/0.2, and the in-place upgrade of a scope from 0.2 to 0.3
-- (tickets #167 and #129, ADR-0011).
--
-- REWRITABLE until the tkos.world/0.3 lock (ADR-0009): it runs only on databases rebuilt from scratch (the
-- isolated acceptance stack and new experiment instances), never on world-02, world-lab, production or the
-- Clark-linked stack.  Each change to the 0.3 contract or registry re-pins this file together with
-- world_v03_profile and docs/contracts/world-profile-0.3.json; the lock (#177) freezes it and the schema returns to
-- append-only.
--
-- 1. The event log accepts 0.3 rows.  0.1 and 0.2 rows keep their meaning: 0.1 rows are still held to the 0.1
--    kinds, and 0.2 rows are now held to the 0.2 kinds explicitly, because the shared kind list grows by the four
--    0.3 kinds.  0.3 rows get their own check (contract 0.3 sections 8 and 14): accept and reject are gone,
--    completion and the plan, checkpoint-change and task-change confirmations are new, and on-behalf recording
--    covers the 0.3 delegable families, which add creating and revising objects.  Categories, outcomes and
--    dispositions are unchanged.
-- 2. The binding gate keeps every prior identity exactly as 0039 pinned it and adds the world 0.3 profile pinned to
--    the current contract and registry bytes.
-- 3. A rebinding (binding_version > 1), which only the control plane may append, now takes the next binding_version
--    and makes exactly one move: a world object from tkos.world/0.2 to tkos.world/0.3.  No other rebinding is
--    implemented by this schema; the earlier bindings stay as they are.
--
-- No new object types, tables or grants.

ALTER TABLE gov_world_events
    DROP CONSTRAINT ck_gov_world_event_contract,
    DROP CONSTRAINT ck_gov_world_event_kind,
    ADD CONSTRAINT ck_gov_world_event_contract
        CHECK (contract_version IN ('tkos.world/0.1','tkos.world/0.2','tkos.world/0.3')),
    ADD CONSTRAINT ck_gov_world_event_kind CHECK (kind IN (
        'object.created','object.revised','state.refreshed','event.recorded','assign','relate',
        'core_battle.marked','issue.raised','issue.routed','issue.owned','issue.disposed','issue.returned',
        'delegation.granted','delegation.revoked','commit','confirm','reconfirm','agreement','review.confirmed',
        'start','deliver','accept','reject','reopen','cancel',
        'complete','plan.confirmed','checkpoint_change.confirmed','task_change.confirmed')),
    -- 0.2 rows: the 0.2 kinds (0039 relied on the shared list for this).
    ADD CONSTRAINT ck_gov_world_event_v02_kind CHECK (contract_version <> 'tkos.world/0.2' OR kind IN (
        'object.created','object.revised','state.refreshed','event.recorded','assign','relate',
        'core_battle.marked','issue.raised','issue.routed','issue.owned','issue.disposed','issue.returned',
        'delegation.granted','delegation.revoked','commit','confirm','reconfirm','agreement','review.confirmed',
        'start','deliver','accept','reject','reopen','cancel')),
    -- 0.3 rows (contract 0.3 section 8): the 0.3 kinds; no phase; a confirmation always has an outcome, the other
    -- withdrawable gate and lifecycle events (completion among them) carry one only when withdrawing, and the
    -- self-loop gates (reconfirmation and the plan, checkpoint-change and task-change confirmations) and record
    -- events never; a disposition exactly on issue.disposed; on-behalf recording only for the 0.3 delegable
    -- families (gates, assignments, lifecycle, issues: owning, disposing and returning, creating and revising
    -- objects), with the external record id and a confirmation time no later than the recording.
    ADD CONSTRAINT ck_gov_world_event_v03 CHECK (contract_version <> 'tkos.world/0.3' OR (
        kind IN ('object.created','object.revised','state.refreshed','event.recorded','assign','relate',
                 'core_battle.marked','issue.raised','issue.routed','issue.owned','issue.disposed','issue.returned',
                 'delegation.granted','delegation.revoked','commit','confirm','reconfirm','agreement',
                 'review.confirmed','start','deliver','reopen','cancel','complete','plan.confirmed',
                 'checkpoint_change.confirmed','task_change.confirmed')
        AND phase IS NULL
        AND CASE WHEN kind = 'confirm' THEN outcome IS NOT NULL
                 WHEN kind IN ('commit','agreement','review.confirmed','start','deliver','reopen','cancel',
                               'complete') THEN outcome IS NULL OR outcome = 'withdrawn'
                 ELSE outcome IS NULL END
        AND (kind = 'issue.disposed') = (disposition IS NOT NULL)
        AND (on_behalf_of IS NULL) = (external_record_id IS NULL)
        AND (on_behalf_of IS NULL) = (external_confirmed_at IS NULL)
        AND (on_behalf_of IS NULL OR kind IN ('object.created','object.revised','assign','core_battle.marked',
                                             'commit','confirm','reconfirm','agreement','review.confirmed',
                                             'plan.confirmed','checkpoint_change.confirmed',
                                             'task_change.confirmed','start','deliver','complete','reopen',
                                             'cancel','issue.owned','issue.disposed','issue.returned'))
        AND (external_record_id IS NULL OR external_record_id ~ '\S')
        AND (external_confirmed_at IS NULL OR external_confirmed_at <= recorded_at)
        AND (detail IS NULL OR jsonb_typeof(detail) = 'object')
        -- contract section 11: only external events and state refreshes may be backdated.
        AND occurred_at <= recorded_at
        AND (kind IN ('event.recorded','state.refreshed') OR occurred_at = recorded_at)));

-- Preserve every prior binding identity exactly as 0039 pinned it; add the world 0.3 identity and the
-- 0.2 -> 0.3 rebinding.
CREATE OR REPLACE FUNCTION gov_binding_insert_gate()
RETURNS trigger
LANGUAGE plpgsql
AS $gov_binding_insert_gate$
DECLARE
    prow record;
    prev record;
BEGIN
    IF NEW.binding_version <> 1 THEN
        IF gov_control_plane_on() IS NOT TRUE THEN
            RAISE EXCEPTION 'rebinding (binding_version>1) requires the control plane'
                USING ERRCODE = '55000';
        END IF;
        -- 0041: a rebinding takes the next binding_version and makes exactly one move, a world object from
        -- tkos.world/0.2 to tkos.world/0.3 (the in-place upgrade, ADR-0011).
        SELECT b.binding_version, b.protocol_id, b.contract_version INTO prev
          FROM gov_object_protocol_bindings b
         WHERE b.scope_id = NEW.scope_id AND b.object_id = NEW.object_id
         ORDER BY b.binding_version DESC
         LIMIT 1;
        IF NOT FOUND OR NEW.binding_version <> prev.binding_version + 1 THEN
            RAISE EXCEPTION 'rebinding object % must take the next binding_version after its current binding',
                NEW.object_id
                USING ERRCODE = '23514';
        END IF;
        IF (prev.protocol_id = 'tkos.world' AND prev.contract_version = 'tkos.world/0.2'
                AND NEW.protocol_id = 'tkos.world' AND NEW.contract_version = 'tkos.world/0.3') IS NOT TRUE THEN
            RAISE EXCEPTION 'rebinding from % % to % % is not implemented by this schema',
                prev.protocol_id, prev.contract_version, NEW.protocol_id, NEW.contract_version
                USING ERRCODE = '23514';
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
    IF NEW.protocol_id = 'tkos.legacy-governed' AND NEW.contract_version = 'tkos.governed/v0.2' THEN
        IF (NEW.profile_id = 'urn:tkos:legacy:governed-v0.2'
                AND NEW.profile_revision = '0.2.0'
                AND NEW.profile_canonical_hash = '93c5278a70c70af453e2f86c6d2b298caefe15b1e14b736c006c817c8a182598'
                AND prow.schema_version = 'tkos.legacy-interpretation-record/0.2') IS NOT TRUE THEN
            RAISE EXCEPTION 'legacy protocol bindings require the pinned legacy interpretation record'
                USING ERRCODE = '23514';
        END IF;
    ELSIF NEW.protocol_id = 'tkos.contract-a' AND NEW.contract_version = 'tkos.contract-a/0.1' THEN
        IF (prow.schema_version = 'tkos.profile-core/0.1'
                AND prow.content->'action_contract_ref'->>'contract_id' = 'tkos.contract-a'
                AND prow.content->'action_contract_ref'->>'revision' = '0.1'
                AND prow.content->'action_contract_ref'->>'content_sha256'
                    = 'fff438ca5eb3b2c709d9911929bc0d8d393a27b42f0af62d48767a2f65388fd4') IS NOT TRUE THEN
            RAISE EXCEPTION 'contract-a bindings require a ProfileCore bound to the exact main contract bytes'
                USING ERRCODE = '23514';
        END IF;
    ELSIF NEW.protocol_id = 'tkos.method' AND NEW.contract_version = 'tkos.method/0.1' THEN
        IF (prow.schema_version = 'tkos.method-profile/0.1'
            AND prow.content->'action_contract_ref'->>'contract_id' = 'tkos.method'
            AND prow.content->'action_contract_ref'->>'revision' = '0.1'
            AND prow.content->'action_contract_ref'->>'content_sha256' = 'b40b5be345ed56256ab5f13e330a091261d1b783f09beadb20e81ac969d44d4b'
            AND prow.content->>'m1a_source_revision' = '21'
            AND prow.content->>'m1b_source_revision' = '837') IS NOT TRUE THEN
            RAISE EXCEPTION 'method bindings require the independently frozen Method profile' USING ERRCODE='23514';
        END IF;
    ELSIF NEW.protocol_id = 'tkos.method' AND NEW.contract_version = 'tkos.method/0.2' THEN
        IF (prow.schema_version = 'tkos.method-profile/0.2'
            AND prow.content->'action_contract_ref'->>'contract_id' = 'tkos.method'
            AND prow.content->'action_contract_ref'->>'revision' = '0.2'
            AND prow.content->'action_contract_ref'->>'content_sha256' = 'b5d476a80fb46937e20402e1ab1f1ba9a077ed8eec5d31a843391447051ff5b8') IS NOT TRUE THEN
            RAISE EXCEPTION 'method 0.2 requires its exact lifecycle contract' USING ERRCODE='23514';
        END IF;
    ELSIF NEW.protocol_id = 'tkos.method' AND NEW.contract_version = 'tkos.method/0.3' THEN
        IF (prow.schema_version = 'tkos.method-profile/0.3'
            AND prow.content->'action_contract_ref'->>'contract_id' = 'tkos.method'
            AND prow.content->'action_contract_ref'->>'revision' = '0.3'
            AND prow.content->'action_contract_ref'->>'content_sha256' = '17f0896993ac91bf232aa8d60de618ccec9b61b1d81fa68f815414943574381d') IS NOT TRUE THEN
            RAISE EXCEPTION 'method 0.3 requires its exact Anchor contract' USING ERRCODE='23514';
        END IF;
    ELSIF NEW.protocol_id = 'tkos.method' AND NEW.contract_version = 'tkos.method/0.4' THEN
        IF (prow.schema_version = 'tkos.method-profile/0.4'
            AND prow.content->'action_contract_ref'->>'contract_id' = 'tkos.method'
            AND prow.content->'action_contract_ref'->>'revision' = '0.4'
            AND prow.content->'action_contract_ref'->>'content_sha256' = '984c3e09dc9771e29e26aea858d19bb4639bb3d93dc4df12841130ef4f8e44aa') IS NOT TRUE THEN
            RAISE EXCEPTION 'method 0.4 requires its exact formal-governance contract' USING ERRCODE='23514';
        END IF;
    ELSIF NEW.protocol_id = 'tkos.method' AND NEW.contract_version = 'tkos.method/0.5' THEN
        IF (prow.schema_version = 'tkos.method-profile/0.5'
            AND prow.content->'action_contract_ref'->>'contract_id' = 'tkos.method'
            AND prow.content->'action_contract_ref'->>'revision' = '0.5'
            AND prow.content->'action_contract_ref'->>'content_sha256' = 'c1b7fddf65c39abd3e6191048501829c1ee43dd93636907557c0f26f1ad13262'
            AND prow.content->'ontology_registry_ref'->>'registry_id' = 'tkos.ontology-registry'
            AND prow.content->'ontology_registry_ref'->>'revision' = '0.7.1'
            AND prow.content->'ontology_registry_ref'->>'content_sha256' = '53074404215f8548fbd914fabbbb19e1f50460ecf5413f4791edc2b7f318a733') IS NOT TRUE THEN
            RAISE EXCEPTION 'method 0.5 requires its exact ontology-alignment contract and registry' USING ERRCODE='23514';
        END IF;
    ELSIF NEW.protocol_id = 'tkos.world' AND NEW.contract_version = 'tkos.world/0.1' THEN
        IF (prow.schema_version = 'tkos.world-profile/0.1'
            AND prow.content->'action_contract_ref'->>'contract_id' = 'tkos.world'
            AND prow.content->'action_contract_ref'->>'revision' = '0.1'
            AND prow.content->'action_contract_ref'->>'content_sha256' = '1a56c60a7210732f51f1bec3d566e725ff27414970ade369bd43aa2fb7792209'
            AND prow.content->'world_registry_ref'->>'registry_id' = 'tkos.world-registry'
            AND prow.content->'world_registry_ref'->>'revision' = '0.1.4'
            AND prow.content->'world_registry_ref'->>'content_sha256' = 'be6559996c8aa10be130758cbdfbf72e8940b01f6bb2d8f6dbd3a1b54062cefd') IS NOT TRUE THEN
            RAISE EXCEPTION 'world 0.1 requires its exact business-world contract and registry' USING ERRCODE='23514';
        END IF;
    ELSIF NEW.protocol_id = 'tkos.world' AND NEW.contract_version = 'tkos.world/0.2' THEN
        IF (prow.schema_version = 'tkos.world-profile/0.2'
            AND prow.content->'action_contract_ref'->>'contract_id' = 'tkos.world'
            AND prow.content->'action_contract_ref'->>'revision' = '0.2'
            AND prow.content->'action_contract_ref'->>'content_sha256' = 'aac8b40d6f3310d55667dfc41f3225fb95f6649495c6c919f3a8ef694e7dc6ef'
            AND prow.content->'world_registry_ref'->>'registry_id' = 'tkos.world-registry'
            AND prow.content->'world_registry_ref'->>'revision' = '0.2.0'
            AND prow.content->'world_registry_ref'->>'content_sha256' = '1d5731ce51596d932be1e4fdff8a6c62c9f5bd64b48f11aa7fc36081ac729d1d') IS NOT TRUE THEN
            RAISE EXCEPTION 'world 0.2 requires its exact business-world contract and registry' USING ERRCODE='23514';
        END IF;
    ELSIF NEW.protocol_id = 'tkos.world' AND NEW.contract_version = 'tkos.world/0.3' THEN
        IF (prow.schema_version = 'tkos.world-profile/0.3'
            AND prow.content->'action_contract_ref'->>'contract_id' = 'tkos.world'
            AND prow.content->'action_contract_ref'->>'revision' = '0.3'
            AND prow.content->'action_contract_ref'->>'content_sha256' = '31aaec838722aa8f3c04bc0a523238bc171d33ccfe26db4d85915569876e8ead'
            AND prow.content->'world_registry_ref'->>'registry_id' = 'tkos.world-registry'
            AND prow.content->'world_registry_ref'->>'revision' = '0.3.0'
            AND prow.content->'world_registry_ref'->>'content_sha256' = '259ab7e25892635ffcf96ca2352ae742bb960a3043f8a36604f367683a0fe638') IS NOT TRUE THEN
            RAISE EXCEPTION 'world 0.3 requires its exact business-world contract and registry' USING ERRCODE='23514';
        END IF;
    ELSE
        RAISE EXCEPTION 'protocol % contract version % is not implemented by this schema',
            NEW.protocol_id, NEW.contract_version
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END
$gov_binding_insert_gate$;
