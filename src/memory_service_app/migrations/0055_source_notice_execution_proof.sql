-- A live notification watch may inspect only its exact original execution proof.
-- Reuse the existing lease/authority gate and server-derived source roots.
CREATE FUNCTION gov_source_notice_execution_proof(p_key text,p_digest text,p_receipt uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE roots jsonb; g jsonb; receipt jsonb; proof jsonb;
BEGIN
    roots:=public.gov_source_notice_read_roots();
    IF roots IS NULL THEN RETURN NULL; END IF;
    g:=roots->'context';
    receipt:=public.gov_source_notice_read('receipt',NULL,p_key,NULL);
    IF receipt IS NULL OR receipt->>'receipt_id' IS DISTINCT FROM p_receipt::text THEN RETURN NULL; END IF;
    SELECT jsonb_build_object('receipt_id',h.payload->'execution_timing'->'receipt_id',
        'execution_hash',h.payload->'execution_timing'->'execution_hash',
        'readback_at',h.payload->'execution_timing'->'readback_at','readback',h.payload->'execution_timing'->'readback')
      INTO proof FROM public.gov_world_app_source_imports h
      JOIN jsonb_array_elements(roots->'imports') AS picked(item) ON h.import_id=(item->>'import_id')::uuid
      WHERE h.scope_id=(g->>'scope_id')::uuid AND h.principal_id=(g->>'principal_id')::uuid
        AND h.selection_id=(g->>'selection_id')::uuid AND h.selection_version=(g->>'selection_version')::integer
        AND h.payload->'execution_timing'->>'action_key'=p_key
        AND h.payload->'execution_timing'->>'request_digest'=p_digest
        AND h.payload->'execution_timing'->>'execution_hash'=receipt->>'request_hash'
        AND h.payload->'execution_timing'->>'receipt_id'=receipt->>'receipt_id'
        AND h.payload->'execution_timing'->>'readback_at' IS NOT NULL
        AND h.payload->'execution_timing'->>'readback' IN ('verified','verified_but_superseded')
        AND ((item->>'managed_action_key'=p_key AND item->'payload'->'task_request'->>'digest'=p_digest)
          OR EXISTS(SELECT 1 FROM public.gov_world_app_work_items w
            WHERE w.scope_id=h.scope_id AND w.principal_id=h.principal_id
              AND roots->'work_ids' ? w.item_id::text
              AND w.item_id::text=h.payload->'execution_timing'->>'work_item_id'
              AND w.version=(SELECT max(v.version) FROM public.gov_world_app_work_items v
                WHERE v.scope_id=w.scope_id AND v.principal_id=w.principal_id AND v.item_id=w.item_id)
              AND w.payload->'request'->>'digest'=p_digest AND w.payload#>>'{request,command,action,idempotency_key}'=p_key
              AND (item->'payload'->'work_item'->>'item_id'=w.item_id::text
                OR item->'payload'->'source_change_group'->'review_work_item'->>'item_id'=w.item_id::text
                OR item->'payload'->'source_reconciliation'->'result'->'review_work_item'->>'item_id'=w.item_id::text)))
      ORDER BY (h.payload->'execution_timing'->>'readback_at')::timestamptz,h.version LIMIT 1;
    RETURN proof;
END
$$;
REVOKE ALL ON FUNCTION gov_source_notice_execution_proof(text,text,uuid) FROM PUBLIC;
DO $grant$
DECLARE grantee_name text;
BEGIN
    FOR grantee_name IN SELECT DISTINCT grantee FROM information_schema.role_table_grants WHERE table_schema='public'
        AND table_name='runtime_tasks' AND privilege_type='UPDATE' AND grantee<>CURRENT_USER AND grantee<>'PUBLIC'
    LOOP
        EXECUTE format('GRANT EXECUTE ON FUNCTION gov_source_notice_execution_proof(text,text,uuid) TO %I',grantee_name);
    END LOOP;
END
$grant$;
