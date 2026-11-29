-- Read-only, task/lease/watch-bound source pending proof. No human credential,
-- caller-supplied root list, general private query or World write capability.
CREATE FUNCTION gov_source_notice_read_mode() RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT NULLIF(current_setting('app.source_notice_read_task',true),'') IS NOT NULL
$$;
CREATE FUNCTION gov_source_notice_read_gate() RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE t public.runtime_tasks%ROWTYPE; w public.gov_world_source_notice_watches%ROWTYPE;
        b public.gov_world_source_notice_bindings%ROWTYPE; s public.gov_world_app_source_selections%ROWTYPE;
        sc public.gov_scopes%ROWTYPE; v_task uuid; claim uuid;
BEGIN
    v_task:=NULLIF(current_setting('app.source_notice_read_task',true),'')::uuid;
    claim:=NULLIF(current_setting('app.source_notice_read_lease',true),'')::uuid;
    IF v_task IS NULL OR claim IS NULL THEN RETURN NULL; END IF;
    PERFORM set_config('app.source_notice_internal','on',true);
    SELECT * INTO t FROM public.runtime_tasks x WHERE x.task_id=v_task AND x.task_type='world.source-notification'
        AND x.state='in_progress' AND x.lease_token=claim AND x.lease_expires_at>clock_timestamp();
    IF NOT FOUND THEN RETURN NULL; END IF;
    SELECT * INTO w FROM public.gov_world_source_notice_watches
        WHERE scope_id=(t.payload->>'scope_id')::uuid AND principal_id=(t.payload->>'principal_id')::uuid
          AND watch_id=(t.payload->>'watch_id')::uuid ORDER BY version DESC LIMIT 1;
    IF NOT FOUND OR w.task_id IS DISTINCT FROM v_task OR w.payload->>'enabled' IS DISTINCT FROM 'true' THEN RETURN NULL; END IF;
    PERFORM set_config('app.runtime_write_capability','world-runtime-a1',true);
    PERFORM set_config('app.governed_scope_id',w.scope_id::text,true);
    PERFORM set_config('app.source_notice_scope',w.scope_id::text,true);
    PERFORM set_config('app.source_notice_person',w.principal_id::text,true);
    SELECT * INTO sc FROM public.gov_scopes WHERE scope_id=w.scope_id AND tenant_id=t.tenant_id AND company_id=t.organization_id;
    IF NOT FOUND THEN RETURN NULL; END IF;
    SELECT * INTO b FROM public.gov_world_source_notice_bindings WHERE scope_id=w.scope_id AND principal_id=w.principal_id ORDER BY version DESC LIMIT 1;
    SELECT * INTO s FROM public.gov_world_app_source_selections WHERE scope_id=w.scope_id AND principal_id=w.principal_id AND selection_id=w.selection_id ORDER BY version DESC LIMIT 1;
    IF b.version IS DISTINCT FROM w.binding_version OR b.payload->>'status' IS DISTINCT FROM 'active'
        OR s.version IS DISTINCT FROM w.selection_version OR s.status IS DISTINCT FROM 'active'
        OR NOT EXISTS(SELECT 1 FROM public.gov_principals p WHERE p.scope_id=w.scope_id AND p.principal_id=w.principal_id AND p.active AND p.principal_type='human')
        OR NOT EXISTS(SELECT 1 FROM public.gov_role_assignments a WHERE a.scope_id=w.scope_id AND a.principal_id=w.principal_id AND a.active
            AND a.valid_from<=clock_timestamp() AND (a.valid_to IS NULL OR a.valid_to>clock_timestamp())) THEN RETURN NULL; END IF;
    RETURN jsonb_build_object('scope_id',w.scope_id,'principal_id',w.principal_id,'selection_id',w.selection_id,'selection_version',w.selection_version,
        'watch_id',w.watch_id,'tenant_id',sc.tenant_id,'company_id',sc.company_id,'auth_epoch',sc.auth_epoch,'provider',b.payload->'provider');
EXCEPTION WHEN invalid_text_representation THEN RETURN NULL;
END
$$;
CREATE FUNCTION gov_source_notice_read_context(p_task uuid,p_lease uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
BEGIN
    PERFORM set_config('app.source_notice_read_task',p_task::text,true);
    PERFORM set_config('app.source_notice_read_lease',p_lease::text,true);
    RETURN public.gov_source_notice_read_gate();
END
$$;

-- Deliberately no direct table SELECT in purpose mode. Each finite projection
-- below rederives roots from the live watch/import relationship under owner
-- scope, and returns only the needed fields. Normal human reads are unchanged.
DO $restrict$
DECLARE target text;
BEGIN
    FOREACH target IN ARRAY ARRAY['gov_world_app_source_selections','gov_world_app_source_runs','gov_world_app_source_imports','gov_world_app_work_items',
        'gov_world_source_notice_oauth','gov_world_source_notice_bindings','gov_world_source_notice_watches','runtime_tasks',
        'gov_objects','gov_object_revisions','gov_action_receipts','gov_world_events','gov_principals','gov_role_assignments',
        'gov_object_protocol_bindings','gov_method_profile_revisions','gov_protocol_support_registry','gov_workspace_v02_assets','gov_workspace_v02_events']
    LOOP
        IF NOT (SELECT relrowsecurity FROM pg_class WHERE oid=target::regclass) THEN
            EXECUTE format('CREATE POLICY %I ON %I FOR ALL USING(true) WITH CHECK(true)',target||'_notice_preserve',target);
        END IF;
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY',target);
        EXECUTE format('CREATE POLICY %I ON %I AS RESTRICTIVE FOR SELECT USING (NOT gov_source_notice_read_mode() OR gov_source_notice_internal_on())',target||'_notice_purpose',target);
    END LOOP;
END
$restrict$;

CREATE FUNCTION gov_source_notice_read_roots() RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE g jsonb; imports jsonb; ids jsonb;
BEGIN
    g:=public.gov_source_notice_read_gate();
    IF g IS NULL THEN RETURN NULL; END IF;
    SELECT COALESCE(jsonb_agg(to_jsonb(i)),'[]'::jsonb) INTO imports FROM (
        SELECT DISTINCT ON(import_id) * FROM public.gov_world_app_source_imports WHERE scope_id=(g->>'scope_id')::uuid
        AND principal_id=(g->>'principal_id')::uuid AND selection_id=(g->>'selection_id')::uuid
        AND selection_version=(g->>'selection_version')::integer ORDER BY import_id,version DESC) i;
    SELECT COALESCE(jsonb_agg(DISTINCT id),'[]'::jsonb) INTO ids FROM (
        SELECT i->'payload'->'work_item'->>'item_id' AS id FROM jsonb_array_elements(imports) i UNION ALL
        SELECT i->'payload'->'source_change_group'->'review_work_item'->>'item_id' FROM jsonb_array_elements(imports) i UNION ALL
        SELECT i->'payload'->'source_reconciliation'->'result'->'review_work_item'->>'item_id' FROM jsonb_array_elements(imports) i) x WHERE id IS NOT NULL;
    RETURN jsonb_build_object('context',g,'imports',imports,'work_ids',ids);
END
$$;

CREATE FUNCTION gov_source_notice_read(p_kind text,p_id uuid,p_key text,p_version integer) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE roots jsonb; g jsonb; i jsonb; q jsonb; field jsonb; block_id text; component_id text; target uuid;
    w public.gov_world_app_work_items%ROWTYPE; r public.gov_action_receipts%ROWTYPE; h public.gov_objects%ROWTYPE;
    rev public.gov_object_revisions%ROWTYPE; bind public.gov_object_protocol_bindings%ROWTYPE;
    profile jsonb; support jsonb; value jsonb; params jsonb; safe_request jsonb; safe_change jsonb;
    correct_target boolean; allowed_key boolean; allowed_receipt boolean; detail boolean:=false; found_import boolean:=false;
BEGIN
    roots:=public.gov_source_notice_read_roots();
    IF roots IS NULL THEN RETURN NULL; END IF;
    g:=roots->'context';
    IF p_kind='context' THEN RETURN g; END IF;
    IF p_kind='imports' THEN
        SELECT COALESCE(jsonb_agg(jsonb_build_object('import_id',x->>'import_id','status',x->>'status','pending',x->'payload'->'pending',
            'handler',x->'payload'->'handler','work_item',x->'payload'->'work_item','managed_action_key',x->>'managed_action_key',
            'source_event_id',x->>'source_event_id','request_digest',x->'payload'->'task_request'->>'digest',
            'affected_field',x->'payload'->'mapping'->'field'->'target','affected_component_id',x->'payload'->'mapping'->'change'->>'component_id',
            'target_ref',x->'payload'->'item'->>'target_ref','field_key',x->'payload'->'item'->>'field_key',
            'source_change_group',CASE WHEN jsonb_typeof(x->'payload'->'source_change_group')='object' THEN
                jsonb_build_object('review_work_item',x->'payload'->'source_change_group'->'review_work_item',
                'change_event_refs',COALESCE(x->'payload'->'source_change_group'->'change_event_refs','[]'::jsonb)) ELSE NULL END,
            'source_reconciliation',jsonb_build_object('review_work_item',x->'payload'->'source_reconciliation'->'result'->'review_work_item'))),'[]'::jsonb)
          INTO value FROM jsonb_array_elements(roots->'imports') x WHERE x->>'status'<>'empty';
        RETURN value;
    END IF;
    IF p_kind='work_item' THEN
        IF NOT (roots->'work_ids' ? p_id::text) THEN RETURN NULL; END IF;
        SELECT * INTO w FROM public.gov_world_app_work_items WHERE scope_id=(g->>'scope_id')::uuid AND principal_id=(g->>'principal_id')::uuid
            AND item_id=p_id AND (p_version IS NULL OR version=p_version) ORDER BY version DESC LIMIT 1;
        IF NOT FOUND THEN RETURN NULL; END IF;
        q:=w.payload->'request'; params:='{}'::jsonb;
        FOR i IN SELECT x FROM jsonb_array_elements(roots->'imports') x LOOP
            IF i->'payload'->'work_item'->>'item_id'=p_id::text OR i->'payload'->'source_change_group'->'review_work_item'->>'item_id'=p_id::text
                OR i->'payload'->'source_reconciliation'->'result'->'review_work_item'->>'item_id'=p_id::text THEN
                correct_target:=split_part(q->'command'->'baseline'->>'subject_ref','@',1)=split_part(i->'payload'->'item'->>'target_ref','@',1);
                field:=i->'payload'->'mapping'->'field'->'target'; block_id:=field->>'block_id';
                component_id:=i->'payload'->'mapping'->'change'->>'component_id';
                value:=q->'command'->'action'->'params';
                IF correct_target AND field->>'kind'='component' AND q->'command'->'action'->>'action_type'='world_revise_object'
                    AND jsonb_typeof(value->'payload'->'blocks')='object'
                    AND (SELECT count(*) FROM jsonb_object_keys(value->'payload'->'blocks'))=1
                    AND jsonb_array_length(COALESCE(value->'payload'->'blocks'->block_id->'components','[]'::jsonb))=1
                    AND value->'payload'->'blocks'->block_id->'components'->0->>'id'=component_id THEN
                    params:=jsonb_build_object('payload',jsonb_build_object('blocks',jsonb_build_object(block_id,
                        jsonb_build_object('components',value->'payload'->'blocks'->block_id->'components'))));
                ELSIF correct_target AND field->>'kind'='state' AND q->'command'->'action'->>'action_type'='world_refresh_state'
                    AND value->'payload'->'blocks' ? block_id THEN
                    params:=jsonb_build_object('payload',jsonb_build_object('blocks',jsonb_build_object(block_id,value->'payload'->'blocks'->block_id)));
                ELSIF correct_target AND field->>'kind' NOT IN ('component','state') AND q->'command'->'action'->>'action_type'='world_relate' AND value->>'field'='depends_on' THEN
                    params:=jsonb_build_object('field','depends_on','refs',value->'refs');
                END IF;
            END IF;
        END LOOP;
        safe_request:=CASE WHEN q IS NULL THEN NULL ELSE jsonb_build_object('interface_version',q->'interface_version','digest',q->'digest',
            'command',jsonb_build_object('baseline',jsonb_build_object('subject_ref',q->'command'->'baseline'->'subject_ref'),
                'source',jsonb_build_object('event_ref',q->'command'->'source'->'event_ref'),
                'action',jsonb_build_object('action_type',q->'command'->'action'->'action_type','idempotency_key',q->'command'->'action'->'idempotency_key','params',params))) END;
        q:=w.payload->'source_change';
        SELECT COALESCE(jsonb_agg(jsonb_build_object('import_id',x->'import_id','request_digest',x->'request_digest')),'[]'::jsonb)
            INTO value FROM jsonb_array_elements(COALESCE(q->'related_requests','[]'::jsonb)) x;
        safe_change:=CASE WHEN q IS NULL THEN NULL ELSE jsonb_build_object('source_import_id',q->'source_import_id','related_requests',value,
            'field_key',q->'field_key','target_ref',q->'target_ref','request',CASE WHEN q->'request' IS NULL OR q->'request'='null'::jsonb THEN NULL
                ELSE jsonb_build_object('digest',q->'request'->'digest') END) END;
        RETURN jsonb_build_object('item_id',w.item_id,'version',w.version,'status',w.status,'created_at',w.created_at,
            'payload',jsonb_build_object('pending',CASE WHEN w.payload->'pending' IS NULL THEN NULL ELSE jsonb_build_object('reason',w.payload->'pending'->'reason') END,
                'request',safe_request,'submission',CASE WHEN w.payload->'submission' IS NULL OR w.payload->'submission'='null'::jsonb THEN NULL ELSE
                    jsonb_build_object('request',jsonb_build_object('digest',w.payload->'submission'->'request'->'digest')) END,
                'source_change',safe_change,'last_error',jsonb_build_object('code',w.payload->'last_error'->'code'),
                'result',CASE WHEN jsonb_typeof(w.payload->'result')='object' THEN jsonb_build_object('readback',w.payload->'result'->'readback','receipt',jsonb_build_object('receipt_id',w.payload->'result'->'receipt'->'receipt_id')) ELSE NULL END,
                'verification',CASE WHEN jsonb_typeof(w.payload->'verification')='object' THEN jsonb_build_object('readback',w.payload->'verification'->'readback','receipt',jsonb_build_object('receipt_id',w.payload->'verification'->'receipt'->'receipt_id')) ELSE NULL END));
    END IF;
    IF p_kind='receipt' THEN
        SELECT EXISTS(SELECT 1 FROM jsonb_array_elements(roots->'imports') x WHERE x->>'managed_action_key'=p_key)
            OR EXISTS(SELECT 1 FROM public.gov_world_app_work_items x WHERE x.scope_id=(g->>'scope_id')::uuid AND x.principal_id=(g->>'principal_id')::uuid
                AND roots->'work_ids' ? x.item_id::text AND (x.payload#>>'{request,command,action,idempotency_key}'=p_key OR x.payload#>>'{request,command,idempotency_key}'=p_key)) INTO allowed_key;
        SELECT EXISTS(SELECT 1 FROM public.gov_world_app_work_items x WHERE x.scope_id=(g->>'scope_id')::uuid AND x.principal_id=(g->>'principal_id')::uuid
            AND roots->'work_ids' ? x.item_id::text AND (x.payload#>>'{result,receipt,receipt_id}'=p_id::text OR x.payload#>>'{verification,receipt,receipt_id}'=p_id::text)) INTO allowed_receipt;
        IF (p_key IS NOT NULL AND allowed_key IS NOT TRUE) OR (p_key IS NULL AND allowed_receipt IS NOT TRUE) THEN RETURN NULL; END IF;
        SELECT * INTO r FROM public.gov_action_receipts WHERE scope_id=(g->>'scope_id')::uuid AND principal_id=(g->>'principal_id')::uuid
            AND (p_key IS NOT NULL AND idempotency_key=p_key OR p_key IS NULL AND receipt_id=p_id);
        IF NOT FOUND THEN RETURN NULL; END IF;
        RETURN jsonb_build_object('receipt_id',r.receipt_id,'principal_id',r.principal_id,'action_type',r.action_type,'request_hash',r.request_hash,
            'recorded_at',r.recorded_at,'status',r.status);
    END IF;
    IF p_kind='event_links' THEN
        IF NOT EXISTS(WITH RECURSIVE changes(id) AS (
            SELECT (x->>'source_event_id')::uuid FROM jsonb_array_elements(roots->'imports') x WHERE x->>'source_event_id' IS NOT NULL
            UNION SELECT e.event_id FROM public.gov_world_events e JOIN changes c ON e.supersedes_event_id=c.id WHERE e.scope_id=(g->>'scope_id')::uuid
        ) SELECT 1 FROM changes WHERE id=p_id) THEN RETURN NULL; END IF;
        SELECT jsonb_build_object('event_id',e.event_id,'recorded_at',e.recorded_at,
            'corrected_by',COALESCE((SELECT jsonb_agg(x.event_id) FROM public.gov_world_events x WHERE x.scope_id=e.scope_id AND x.supersedes_event_id=e.event_id AND x.category='correction'),'[]'::jsonb),
            'withdrawn_by',COALESCE((SELECT jsonb_agg(x.event_id) FROM public.gov_world_events x WHERE x.scope_id=e.scope_id AND x.supersedes_event_id=e.event_id AND x.category<>'correction'),'[]'::jsonb)) INTO value
            FROM public.gov_world_events e WHERE e.scope_id=(g->>'scope_id')::uuid AND e.event_id=p_id;
        RETURN value;
    END IF;
    IF p_kind='task_fields' THEN
        SELECT x INTO i FROM jsonb_array_elements(roots->'imports') x WHERE x->>'import_id'=p_id::text;
        IF NOT FOUND OR i->'payload'->'item'->>'target_ref' IS NULL THEN RETURN NULL; END IF;
        target:=split_part(i->'payload'->'item'->>'target_ref','@',1)::uuid;
        field:=i->'payload'->'mapping'->'field'->'target'; block_id:=field->>'block_id'; component_id:=i->'payload'->'mapping'->'change'->>'component_id';
        IF p_version IS NOT NULL AND p_version<>substring(i->'payload'->'item'->>'target_ref' from '@([0-9]+)')::integer
            AND p_version<>COALESCE(substring(i->'payload'->'task_request'->'command'->'baseline'->>'subject_ref' from '@([0-9]+)'),'0')::integer
            AND NOT EXISTS(SELECT 1 FROM public.gov_world_app_work_items x WHERE x.scope_id=(g->>'scope_id')::uuid AND x.principal_id=(g->>'principal_id')::uuid
                AND roots->'work_ids' ? x.item_id::text AND split_part(x.payload#>>'{request,command,baseline,subject_ref}','@',1)=target::text
                AND substring(x.payload#>>'{request,command,baseline,subject_ref}' from '@([0-9]+)')::integer=p_version) THEN RETURN NULL; END IF;
        SELECT * INTO h FROM public.gov_objects WHERE scope_id=(g->>'scope_id')::uuid AND object_id=target AND object_type='Task';
        IF NOT FOUND THEN RETURN NULL; END IF;
        SELECT * INTO bind FROM public.gov_object_protocol_bindings WHERE scope_id=h.scope_id AND object_id=target ORDER BY binding_version DESC LIMIT 1;
        SELECT to_jsonb(p) INTO profile FROM public.gov_method_profile_revisions p WHERE p.scope_id=h.scope_id AND p.profile_id=bind.profile_id AND p.revision=bind.profile_revision;
        SELECT to_jsonb(s) INTO support FROM public.gov_protocol_support_registry s WHERE s.scope_id=h.scope_id AND s.protocol_id=bind.protocol_id AND s.contract_version=bind.contract_version ORDER BY registry_seq DESC LIMIT 1;
        SELECT * INTO rev FROM public.gov_object_revisions WHERE scope_id=h.scope_id AND object_id=target
            AND (p_version IS NULL AND revision_id=h.latest_revision_id OR p_version IS NOT NULL AND object_version=p_version);
        IF NOT FOUND THEN RETURN NULL; END IF;
        IF field->>'kind'='component' THEN
            SELECT x INTO value FROM jsonb_array_elements(COALESCE(rev.payload->'blocks'->block_id->'components','[]'::jsonb)) x WHERE x->>'id'=component_id;
        ELSIF field->>'kind'='state' THEN
            SELECT r.payload->'blocks'->block_id INTO value FROM public.gov_object_revisions r JOIN public.gov_objects o ON o.scope_id=r.scope_id AND o.object_id=r.object_id
                WHERE r.scope_id=h.scope_id AND o.object_type='StateSnapshot' AND r.payload->'subject_ref'->>'object_id'=target::text
                ORDER BY (r.payload->>'as_of')::timestamptz DESC LIMIT 1;
        ELSE value:=rev.payload->'depends_on'; END IF;
        RETURN jsonb_build_object('task_id',target,'object_version',rev.object_version,'field',field,'component_id',component_id,'value',value,
            'binding',to_jsonb(bind),'profile',profile,'registry',support);
    END IF;
    RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION gov_source_notice_read_gate(),gov_source_notice_read_roots(),gov_source_notice_read_context(uuid,uuid),
    gov_source_notice_read(text,uuid,text,integer) FROM PUBLIC;
DO $grant$
DECLARE grantee_name text;
BEGIN
    FOR grantee_name IN SELECT DISTINCT grantee FROM information_schema.role_table_grants WHERE table_schema='public'
        AND table_name='runtime_tasks' AND privilege_type='UPDATE' AND grantee<>CURRENT_USER AND grantee<>'PUBLIC'
    LOOP
        EXECUTE format('GRANT EXECUTE ON FUNCTION gov_source_notice_read_context(uuid,uuid),gov_source_notice_read(text,uuid,text,integer) TO %I',grantee_name);
    END LOOP;
END
$grant$;
