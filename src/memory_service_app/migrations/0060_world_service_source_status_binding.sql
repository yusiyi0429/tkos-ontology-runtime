-- Import versions are local to an import, not a chronology across source choices.
CREATE OR REPLACE FUNCTION gov_world_service_source_status(p_event uuid) RETURNS jsonb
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
    PERFORM set_config('app.world_source_status_internal','on',true);
    SELECT i.* INTO original FROM public.gov_world_app_source_imports i
      LEFT JOIN LATERAL (
        SELECT selection_id,selection_version FROM public.gov_world_source_services
          WHERE scope_id=s AND principal_id=i.principal_id ORDER BY version DESC LIMIT 1
      ) g ON true
      WHERE i.scope_id=s AND i.source_event_id=p_event AND i.payload->'source'->>'service' IS NOT NULL
      ORDER BY COALESCE(i.selection_id=g.selection_id AND i.selection_version=g.selection_version,false) DESC,
               i.recorded_at DESC,i.import_id DESC,i.version DESC LIMIT 1;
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
