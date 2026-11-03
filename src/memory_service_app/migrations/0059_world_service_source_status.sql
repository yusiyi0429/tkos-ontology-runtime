-- A person may check whether shared service evidence is current without reading
-- another principal's private workflow, requests, confirmations or credentials.
CREATE FUNCTION gov_world_service_source_status_internal() RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT current_setting('app.world_source_status_internal',true)='on'
       AND current_user=(SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname=current_database())
$$;
CREATE POLICY gov_world_app_source_imports_status ON gov_world_app_source_imports FOR SELECT
    USING(gov_scope_matches(scope_id) AND gov_world_service_source_status_internal());
CREATE POLICY gov_world_app_source_selections_status ON gov_world_app_source_selections FOR SELECT
    USING(gov_scope_matches(scope_id) AND gov_world_service_source_status_internal());

CREATE FUNCTION gov_world_service_source_status(p_event uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE s uuid; original public.gov_world_app_source_imports%ROWTYPE;
        chosen public.gov_world_app_source_selections%ROWTYPE; result jsonb;
        previous_setting text:=current_setting('app.world_source_status_internal',true);
BEGIN
    s:=NULLIF(current_setting('app.governed_scope_id',true),'')::uuid;
    IF s IS NULL OR NOT EXISTS (
        SELECT 1 FROM public.gov_credentials c JOIN public.gov_principals p
          ON p.scope_id=c.scope_id AND p.principal_id=c.principal_id
        WHERE c.scope_id=s AND public.gov_credential_matches(c.credential_digest)
          AND c.revoked_at IS NULL AND (c.expires_at IS NULL OR c.expires_at>clock_timestamp()) AND p.active
    ) THEN RAISE insufficient_privilege; END IF;
    -- A caller cannot activate this owner-only projection by setting its flag.
    PERFORM set_config('app.world_source_status_internal','on',true);
    SELECT * INTO original FROM public.gov_world_app_source_imports
      WHERE scope_id=s AND source_event_id=p_event AND payload->'source'->>'service' IS NOT NULL
      ORDER BY version DESC,recorded_at DESC LIMIT 1;
    IF FOUND THEN
      SELECT * INTO chosen FROM public.gov_world_app_source_selections
        WHERE scope_id=s AND principal_id=original.principal_id AND selection_id=original.selection_id
        ORDER BY version DESC LIMIT 1;
      IF chosen.status IS DISTINCT FROM 'active' OR chosen.version IS DISTINCT FROM original.selection_version
      THEN result:=jsonb_build_object('status','authorization_changed');
      ELSIF original.payload->>'source_status' IN ('superseded','revoked','version_unresolved')
      THEN result:=jsonb_build_object('status',original.payload->>'source_status');
      ELSIF EXISTS (
        SELECT 1 FROM public.gov_world_app_source_imports other
        WHERE other.scope_id=s AND other.principal_id=original.principal_id
          AND other.source_item_id=original.source_item_id AND other.source_version<>original.source_version
          AND other.payload->'source'->>'source_id'=original.payload->'source'->>'source_id'
          AND other.payload->'source'->>'adapter'=original.payload->'source'->>'adapter'
          AND other.created_at>original.created_at
      ) THEN result:=jsonb_build_object('status','version_unresolved');
      ELSE result:=jsonb_build_object('status','active'); END IF;
    END IF;
    PERFORM set_config('app.world_source_status_internal',COALESCE(previous_setting,''),true);
    RETURN result;
EXCEPTION WHEN OTHERS THEN
    PERFORM set_config('app.world_source_status_internal',COALESCE(previous_setting,''),true);
    RAISE;
END
$$;
REVOKE ALL ON FUNCTION gov_world_service_source_status(uuid) FROM PUBLIC;
DO $grants$
DECLARE grantee_name text;
BEGIN
    FOR grantee_name IN SELECT DISTINCT grantee FROM information_schema.role_table_grants
      WHERE table_schema='public' AND table_name='gov_object_revisions'
        AND privilege_type='SELECT' AND grantee<>CURRENT_USER AND grantee<>'PUBLIC'
    LOOP
        EXECUTE format('GRANT EXECUTE ON FUNCTION gov_world_service_source_status(uuid) TO %I',grantee_name);
    END LOOP;
END
$grants$;
