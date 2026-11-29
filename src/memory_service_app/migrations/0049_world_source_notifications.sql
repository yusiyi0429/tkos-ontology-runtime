-- Private operational consent/observations only; no business facts or roles.
CREATE TABLE gov_world_source_notice_oauth (
    scope_id uuid NOT NULL, principal_id uuid NOT NULL, challenge_id uuid NOT NULL,
    version integer NOT NULL CHECK(version>0), state_digest text NOT NULL CHECK(state_digest ~ '^[0-9a-f]{64}$'),
    expires_at timestamptz NOT NULL, payload jsonb NOT NULL CHECK(jsonb_typeof(payload)='object'),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(scope_id,principal_id,challenge_id,version),
    FOREIGN KEY(scope_id,principal_id) REFERENCES gov_principals(scope_id,principal_id)
);
CREATE UNIQUE INDEX gov_world_source_notice_oauth_nonce ON gov_world_source_notice_oauth(state_digest) WHERE version=1;
CREATE TABLE gov_world_source_notice_bindings (
    scope_id uuid NOT NULL, principal_id uuid NOT NULL, binding_id uuid NOT NULL,
    version integer NOT NULL CHECK(version>0), payload jsonb NOT NULL CHECK(jsonb_typeof(payload)='object'),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(scope_id,principal_id,version),
    FOREIGN KEY(scope_id,principal_id) REFERENCES gov_principals(scope_id,principal_id)
);
CREATE TABLE gov_world_source_notice_watches (
    scope_id uuid NOT NULL, principal_id uuid NOT NULL, watch_id uuid NOT NULL,
    version integer NOT NULL CHECK(version>0), selection_id uuid NOT NULL, selection_version integer NOT NULL,
    binding_version integer NOT NULL, task_id uuid NOT NULL REFERENCES runtime_tasks(task_id),
    payload jsonb NOT NULL CHECK(jsonb_typeof(payload)='object'),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(), recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(scope_id,principal_id,watch_id,version),
    FOREIGN KEY(scope_id,principal_id,selection_id,selection_version)
        REFERENCES gov_world_app_source_selections(scope_id,principal_id,selection_id,version),
    FOREIGN KEY(scope_id,principal_id,binding_version)
        REFERENCES gov_world_source_notice_bindings(scope_id,principal_id,version)
);
CREATE INDEX gov_world_source_notice_watch_selection ON gov_world_source_notice_watches(scope_id,principal_id,selection_id,version DESC);

-- Only the bounded SECURITY DEFINER entries below can enter this mode. A GUC
-- set by the application alone never grants owner privileges.
CREATE FUNCTION gov_source_notice_internal_on() RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT current_setting('app.source_notice_internal',true) IS NOT DISTINCT FROM 'on'
       AND current_user=(SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname=current_database())
$$;
CREATE FUNCTION gov_source_notice_source_on(p_scope uuid,p_person uuid) RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT gov_source_notice_internal_on()
       AND p_scope::text=current_setting('app.source_notice_scope',true)
       AND p_person::text=current_setting('app.source_notice_person',true)
$$;
DO $policies$
DECLARE target text;
BEGIN
    FOREACH target IN ARRAY ARRAY['gov_world_source_notice_oauth','gov_world_source_notice_bindings','gov_world_source_notice_watches']
    LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY',target);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY',target);
        EXECUTE format('CREATE TRIGGER %I BEFORE UPDATE OR DELETE ON %I FOR EACH ROW EXECUTE FUNCTION gov_reject_mutation()',target||'_append_only',target);
        EXECUTE format('CREATE POLICY %I ON %I USING (gov_control_plane_on() OR gov_source_notice_internal_on() OR
            (gov_scope_matches(scope_id) AND EXISTS(SELECT 1 FROM gov_credentials c WHERE c.scope_id=%I.scope_id
            AND c.principal_id=%I.principal_id AND gov_credential_matches(c.credential_digest) AND c.revoked_at IS NULL
            AND (c.expires_at IS NULL OR c.expires_at>clock_timestamp()))))',target||'_owner',target,target,target);
    END LOOP;
    FOREACH target IN ARRAY ARRAY['gov_world_app_source_selections','gov_world_app_source_runs','gov_world_app_source_imports','gov_world_app_work_items']
    LOOP
        EXECUTE format('CREATE POLICY %I ON %I FOR SELECT USING (gov_source_notice_source_on(scope_id,principal_id))',target||'_notice_context',target);
    END LOOP;
END
$policies$;

-- The opaque OAuth state permits only a bounded proof exchange, never a World
-- binding activation or a credential/role change. No code/token is stored.
CREATE FUNCTION gov_source_notice_oauth_claim(p_digest text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE r public.gov_world_source_notice_oauth%ROWTYPE; claim uuid := gen_random_uuid();
BEGIN
    IF p_digest !~ '^[0-9a-f]{64}$' THEN RETURN NULL; END IF;
    PERFORM set_config('app.source_notice_internal','on',true);
    SELECT * INTO r FROM public.gov_world_source_notice_oauth WHERE state_digest=p_digest ORDER BY version DESC LIMIT 1;
    IF NOT FOUND OR r.expires_at<=clock_timestamp() OR r.payload->>'status' IS DISTINCT FROM 'pending' THEN RETURN NULL; END IF;
    PERFORM set_config('app.runtime_write_capability','world-runtime-a1',true);
    PERFORM set_config('app.governed_scope_id',r.scope_id::text,true);
    PERFORM 1 FROM public.gov_scopes WHERE scope_id=r.scope_id FOR UPDATE;
    SELECT * INTO r FROM public.gov_world_source_notice_oauth WHERE state_digest=p_digest ORDER BY version DESC LIMIT 1;
    IF r.payload->>'status' IS DISTINCT FROM 'pending' OR r.expires_at<=clock_timestamp() THEN RETURN NULL; END IF;
    INSERT INTO public.gov_world_source_notice_oauth VALUES(r.scope_id,r.principal_id,r.challenge_id,r.version+1,r.state_digest,r.expires_at,
        r.payload||jsonb_build_object('status','verifying','claim',claim),clock_timestamp()) RETURNING * INTO r;
    RETURN to_jsonb(r);
END
$$;
CREATE FUNCTION gov_source_notice_oauth_result(p_digest text,p_claim uuid,p_result jsonb) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE r public.gov_world_source_notice_oauth%ROWTYPE;
BEGIN
    PERFORM set_config('app.source_notice_internal','on',true);
    SELECT * INTO r FROM public.gov_world_source_notice_oauth WHERE state_digest=p_digest ORDER BY version DESC LIMIT 1;
    IF NOT FOUND THEN RETURN false; END IF;
    PERFORM set_config('app.runtime_write_capability','world-runtime-a1',true);
    PERFORM set_config('app.governed_scope_id',r.scope_id::text,true);
    PERFORM 1 FROM public.gov_scopes WHERE scope_id=r.scope_id FOR UPDATE;
    SELECT * INTO r FROM public.gov_world_source_notice_oauth WHERE state_digest=p_digest ORDER BY version DESC LIMIT 1;
    IF r.payload->>'status' IS DISTINCT FROM 'verifying' OR r.payload->>'claim' IS DISTINCT FROM p_claim::text OR r.expires_at<=clock_timestamp()
       OR p_result->>'status' IS NULL OR p_result->>'status' NOT IN ('verified','failed') OR jsonb_typeof(p_result) IS DISTINCT FROM 'object'
       OR EXISTS(SELECT 1 FROM jsonb_object_keys(p_result) k WHERE k NOT IN ('status','provider','error_code')) THEN RETURN false; END IF;
    INSERT INTO public.gov_world_source_notice_oauth VALUES(r.scope_id,r.principal_id,r.challenge_id,r.version+1,r.state_digest,r.expires_at,
        (r.payload-'claim')||p_result,clock_timestamp());
    RETURN true;
END
$$;

CREATE FUNCTION gov_source_notice_binding_confirm(p_scope uuid,p_person uuid,p_challenge uuid,p_consent jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE r public.gov_world_source_notice_oauth%ROWTYPE; b public.gov_world_source_notice_bindings%ROWTYPE; v integer;
BEGIN
    -- The API must still carry the current authenticated full person, even
    -- though provider proof has already passed the independent OAuth step.
    IF NOT EXISTS(SELECT 1 FROM public.gov_credentials c WHERE c.scope_id=p_scope AND c.principal_id=p_person
        AND public.gov_credential_matches(c.credential_digest) AND c.access_level='full' AND c.revoked_at IS NULL
        AND (c.expires_at IS NULL OR c.expires_at>clock_timestamp())) THEN RETURN NULL; END IF;
    IF NOT EXISTS(SELECT 1 FROM public.gov_principals p WHERE p.scope_id=p_scope AND p.principal_id=p_person AND p.active AND p.principal_type='human')
       OR NOT EXISTS(SELECT 1 FROM public.gov_role_assignments a WHERE a.scope_id=p_scope AND a.principal_id=p_person
            AND a.active AND a.valid_from<=clock_timestamp() AND (a.valid_to IS NULL OR a.valid_to>clock_timestamp())) THEN RETURN NULL; END IF;
    PERFORM set_config('app.source_notice_internal','on',true);
    SELECT * INTO r FROM public.gov_world_source_notice_oauth WHERE scope_id=p_scope AND principal_id=p_person AND challenge_id=p_challenge ORDER BY version DESC LIMIT 1;
    IF NOT FOUND OR r.payload->>'status' IS DISTINCT FROM 'verified' OR r.expires_at<=clock_timestamp() THEN RETURN NULL; END IF;
    IF EXISTS(SELECT 1 FROM (SELECT DISTINCT ON(principal_id) * FROM public.gov_world_source_notice_bindings
        WHERE scope_id=p_scope ORDER BY principal_id,version DESC) x WHERE x.principal_id<>p_person AND x.payload->>'status'='active'
        AND x.payload->'provider'=r.payload->'provider') THEN RETURN NULL; END IF;
    SELECT * INTO b FROM public.gov_world_source_notice_bindings WHERE scope_id=p_scope AND principal_id=p_person ORDER BY version DESC LIMIT 1;
    v:=COALESCE(b.version,0)+1;
    INSERT INTO public.gov_world_source_notice_bindings VALUES(p_scope,p_person,COALESCE(b.binding_id,gen_random_uuid()),v,
        jsonb_build_object('status','active','challenge_id',p_challenge,'provider',r.payload->'provider','consent',p_consent),clock_timestamp()) RETURNING * INTO b;
    INSERT INTO public.gov_world_source_notice_oauth VALUES(r.scope_id,r.principal_id,r.challenge_id,r.version+1,r.state_digest,r.expires_at,
        r.payload||jsonb_build_object('status','consumed'),clock_timestamp());
    RETURN to_jsonb(b);
END
$$;

-- This entry accepts only the live claim of this ticket's queued watch. It
-- returns bounded operational metadata, never source text or an arbitrary
-- person's private lookup. Holding the scope fence covers the actual send.
CREATE FUNCTION gov_source_notice_task_context(p_task uuid,p_lease uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE t public.runtime_tasks%ROWTYPE; w public.gov_world_source_notice_watches%ROWTYPE;
        b public.gov_world_source_notice_bindings%ROWTYPE; s public.gov_world_app_source_selections%ROWTYPE;
        r public.gov_world_app_source_runs%ROWTYPE; good timestamptz; since timestamptz; pending_since timestamptz; pending boolean; allowed boolean;
BEGIN
    SELECT * INTO t FROM public.runtime_tasks WHERE task_id=p_task AND task_type='world.source-notification'
        AND state='in_progress' AND lease_token=p_lease AND lease_expires_at>clock_timestamp();
    IF NOT FOUND THEN RETURN NULL; END IF;
    PERFORM set_config('app.source_notice_internal','on',true);
    SELECT * INTO w FROM public.gov_world_source_notice_watches
        WHERE watch_id=(t.payload->>'watch_id')::uuid AND scope_id=(t.payload->>'scope_id')::uuid
          AND principal_id=(t.payload->>'principal_id')::uuid ORDER BY version DESC LIMIT 1;
    IF NOT FOUND OR w.task_id IS DISTINCT FROM p_task THEN RETURN NULL; END IF;
    PERFORM set_config('app.runtime_write_capability','world-runtime-a1',true);
    PERFORM set_config('app.governed_scope_id',w.scope_id::text,true);
    PERFORM 1 FROM public.gov_scopes WHERE scope_id=w.scope_id AND tenant_id=t.tenant_id AND company_id=t.organization_id FOR UPDATE;
    IF NOT FOUND THEN RETURN NULL; END IF;
    IF NOT EXISTS(SELECT 1 FROM public.runtime_tasks WHERE task_id=p_task AND task_type='world.source-notification'
        AND state='in_progress' AND lease_token=p_lease AND lease_expires_at>clock_timestamp()) THEN RETURN NULL; END IF;
    SELECT * INTO w FROM public.gov_world_source_notice_watches WHERE scope_id=w.scope_id AND principal_id=w.principal_id AND watch_id=w.watch_id ORDER BY version DESC LIMIT 1;
    IF w.task_id IS DISTINCT FROM p_task THEN RETURN NULL; END IF;
    PERFORM set_config('app.source_notice_scope',w.scope_id::text,true);
    PERFORM set_config('app.source_notice_person',w.principal_id::text,true);
    SELECT * INTO b FROM public.gov_world_source_notice_bindings WHERE scope_id=w.scope_id AND principal_id=w.principal_id ORDER BY version DESC LIMIT 1;
    SELECT * INTO s FROM public.gov_world_app_source_selections WHERE scope_id=w.scope_id AND principal_id=w.principal_id AND selection_id=w.selection_id ORDER BY version DESC LIMIT 1;
    allowed:=w.payload->>'enabled'='true' AND b.version=w.binding_version AND b.payload->>'status'='active'
        AND s.version=w.selection_version AND s.status='active'
        AND EXISTS(SELECT 1 FROM public.gov_principals p WHERE p.scope_id=w.scope_id AND p.principal_id=w.principal_id AND p.active AND p.principal_type='human')
        AND EXISTS(SELECT 1 FROM public.gov_role_assignments a WHERE a.scope_id=w.scope_id AND a.principal_id=w.principal_id
            AND a.active AND a.valid_from<=clock_timestamp() AND (a.valid_to IS NULL OR a.valid_to>clock_timestamp()));
    IF allowed IS NOT TRUE THEN RETURN jsonb_build_object('watch',to_jsonb(w),'allowed',false); END IF;
    SELECT * INTO r FROM public.gov_world_app_source_runs WHERE scope_id=w.scope_id AND principal_id=w.principal_id
        AND selection_id=w.selection_id AND selection_version=w.selection_version
        AND (payload->>'observed_at')::timestamptz<=clock_timestamp()
        ORDER BY (payload->>'observed_at')::timestamptz DESC,recorded_at DESC,run_id DESC LIMIT 1;
    SELECT max((payload->>'observed_at')::timestamptz) INTO good FROM public.gov_world_app_source_runs
        WHERE scope_id=w.scope_id AND principal_id=w.principal_id AND selection_id=w.selection_id AND selection_version=w.selection_version
        AND payload->>'coverage_status'='ready' AND payload->>'delivery_status'='accepted' AND (payload->>'observed_at')::timestamptz<=clock_timestamp();
    SELECT min((payload->>'observed_at')::timestamptz) INTO since FROM public.gov_world_app_source_runs
        WHERE scope_id=w.scope_id AND principal_id=w.principal_id AND selection_id=w.selection_id AND selection_version=w.selection_version
        AND (good IS NULL OR (payload->>'observed_at')::timestamptz>good) AND (payload->>'observed_at')::timestamptz<=clock_timestamp()
        AND (payload->>'coverage_status'<>'ready' OR payload->>'delivery_status'<>'accepted');
    SELECT min(i.created_at) INTO pending_since FROM (SELECT DISTINCT ON(import_id) * FROM public.gov_world_app_source_imports
        WHERE scope_id=w.scope_id AND principal_id=w.principal_id AND selection_id=w.selection_id AND selection_version=w.selection_version
        ORDER BY import_id,version DESC) i WHERE i.status IN ('pending','task_prepared')
        AND NOT EXISTS(SELECT 1 FROM public.gov_action_receipts a WHERE a.scope_id=w.scope_id AND a.principal_id=w.principal_id
            AND a.idempotency_key=i.managed_action_key)
        AND NOT EXISTS(SELECT 1 FROM (SELECT DISTINCT ON(item_id) * FROM public.gov_world_app_work_items
            WHERE scope_id=w.scope_id AND principal_id=w.principal_id ORDER BY item_id,version DESC) x
            WHERE x.item_id::text=i.payload->'work_item'->>'item_id' AND x.status IN ('completed','rejected'));
    pending:=pending_since IS NOT NULL;
    RETURN jsonb_build_object('watch',to_jsonb(w),'allowed',true,'provider',b.payload->'provider','now',clock_timestamp(),
        'latest_run',CASE WHEN r.run_id IS NULL THEN NULL ELSE jsonb_build_object('run_id',r.run_id,'observed_at',r.payload->>'observed_at',
            'coverage_status',r.payload->>'coverage_status','coverage_code',r.payload->>'coverage_code','delivery_status',r.payload->>'delivery_status',
            'pending_count',r.payload->'pending_count') END,'last_complete_check_at',good,'failure_since',since,
            'business_pending',pending,'pending_since',pending_since);
END
$$;

CREATE FUNCTION gov_source_notice_task_append(p_task uuid,p_lease uuid,p_version integer,p_payload jsonb,p_next uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE c jsonb; w public.gov_world_source_notice_watches%ROWTYPE; n public.runtime_tasks%ROWTYPE;
BEGIN
    c:=public.gov_source_notice_task_context(p_task,p_lease);
    IF c IS NULL OR (c->'watch'->>'version')::integer<>p_version OR jsonb_typeof(p_payload)<>'object' THEN RETURN NULL; END IF;
    SELECT * INTO w FROM public.gov_world_source_notice_watches WHERE scope_id=(c->'watch'->>'scope_id')::uuid
        AND principal_id=(c->'watch'->>'principal_id')::uuid AND watch_id=(c->'watch'->>'watch_id')::uuid AND version=p_version;
    IF p_next IS NOT NULL THEN
        SELECT * INTO n FROM public.runtime_tasks WHERE task_id=p_next AND task_type='world.source-notification' AND state='queued';
        IF NOT FOUND OR n.payload<>jsonb_build_object('scope_id',w.scope_id::text,'principal_id',w.principal_id::text,'watch_id',w.watch_id::text)
            OR n.tenant_id<>(SELECT tenant_id FROM public.gov_scopes WHERE scope_id=w.scope_id)
            OR n.organization_id<>(SELECT company_id FROM public.gov_scopes WHERE scope_id=w.scope_id) THEN RETURN NULL; END IF;
    END IF;
    INSERT INTO public.gov_world_source_notice_watches VALUES(w.scope_id,w.principal_id,w.watch_id,w.version+1,w.selection_id,w.selection_version,
        w.binding_version,COALESCE(p_next,w.task_id),p_payload,w.created_at,clock_timestamp()) RETURNING * INTO w;
    RETURN to_jsonb(w);
END
$$;

REVOKE ALL ON FUNCTION gov_source_notice_oauth_claim(text),gov_source_notice_oauth_result(text,uuid,jsonb),
    gov_source_notice_binding_confirm(uuid,uuid,uuid,jsonb),gov_source_notice_task_context(uuid,uuid),
    gov_source_notice_task_append(uuid,uuid,integer,jsonb,uuid) FROM PUBLIC;
DO $grants$
DECLARE grantee_name text; target text;
BEGIN
    FOR grantee_name IN SELECT DISTINCT grantee FROM information_schema.role_table_grants
        WHERE table_schema='public' AND table_name='gov_world_app_source_runs' AND privilege_type='SELECT' AND grantee<>CURRENT_USER AND grantee<>'PUBLIC'
    LOOP
        FOREACH target IN ARRAY ARRAY['gov_world_source_notice_oauth','gov_world_source_notice_bindings','gov_world_source_notice_watches'] LOOP
            EXECUTE format('GRANT SELECT ON %I TO %I',target,grantee_name);
            IF EXISTS(SELECT 1 FROM information_schema.role_table_grants WHERE table_schema='public' AND table_name='gov_world_app_source_runs'
                AND grantee=grantee_name AND privilege_type='INSERT') THEN EXECUTE format('GRANT INSERT ON %I TO %I',target,grantee_name); END IF;
        END LOOP;
        IF EXISTS(SELECT 1 FROM information_schema.role_table_grants WHERE table_schema='public' AND table_name='runtime_tasks' AND grantee=grantee_name AND privilege_type='UPDATE') THEN
            EXECUTE format('GRANT EXECUTE ON FUNCTION gov_source_notice_oauth_claim(text),gov_source_notice_oauth_result(text,uuid,jsonb),gov_source_notice_binding_confirm(uuid,uuid,uuid,jsonb),gov_source_notice_task_context(uuid,uuid),gov_source_notice_task_append(uuid,uuid,integer,jsonb,uuid) TO %I',grantee_name);
        END IF;
    END LOOP;
END
$grants$;
