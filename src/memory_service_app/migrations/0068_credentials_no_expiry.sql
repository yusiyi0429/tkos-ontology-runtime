-- Credentials issued by the plugin's OAuth login no longer expire (ADR-0028,
-- operator decision 2026-11-23). gov_oauth_exchange keeps 0056's body except
-- that the new credential's expires_at is NULL: in the row, in the
-- credential_login_issued event and in the answer. Existing credentials are
-- not changed here; production sets them with the control plane's
-- set-credential-expiry after release. CREATE OR REPLACE keeps 0044's grants.
CREATE OR REPLACE FUNCTION gov_oauth_exchange(p_code_digest text, p_client_id text, p_credential_digest text,
                                              p_issued_to text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE v_code public.gov_oauth_codes%ROWTYPE; v_link public.gov_login_account_principals%ROWTYPE;
        v_now timestamptz; v_credential uuid := gen_random_uuid();
        v_issued_to text := left(NULLIF(btrim(COALESCE(p_issued_to,'')),''),200);
        v_replaced jsonb; v_epoch bigint;
BEGIN
    PERFORM public.gov_login_open(NULL);
    IF (p_code_digest ~ '^[0-9a-f]{64}$' AND p_credential_digest ~ '^[0-9a-f]{64}$') IS NOT TRUE THEN
        RETURN jsonb_build_object('error','invalid_grant');
    END IF;
    SELECT * INTO v_code FROM public.gov_oauth_codes WHERE code_digest=p_code_digest;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('error','invalid_grant');
    END IF;
    PERFORM public.gov_login_open(v_code.scope_id);
    PERFORM 1 FROM public.gov_scopes WHERE scope_id=v_code.scope_id FOR UPDATE;
    PERFORM public.gov_login_open(NULL);
    SELECT * INTO v_code FROM public.gov_oauth_codes WHERE code_digest=p_code_digest FOR UPDATE;
    v_now := clock_timestamp();
    IF v_code.used_at IS NOT NULL OR v_code.expires_at <= v_now OR v_code.client_id <> p_client_id THEN
        RETURN jsonb_build_object('error','invalid_grant');
    END IF;
    SELECT * INTO v_link FROM public.gov_login_account_principals
        WHERE scope_id=v_code.scope_id AND principal_id=v_code.principal_id AND account_id=v_code.account_id;
    IF NOT FOUND OR NOT public.gov_login_person_ok(v_code.scope_id, v_code.principal_id) THEN
        RETURN jsonb_build_object('error','invalid_grant');
    END IF;
    PERFORM public.gov_login_open(v_code.scope_id);
    SELECT COALESCE(jsonb_agg(c.credential_id ORDER BY c.credential_id),'[]'::jsonb) INTO v_replaced
        FROM public.gov_credentials c
        WHERE c.scope_id=v_code.scope_id AND c.principal_id=v_code.principal_id AND c.revoked_at IS NULL
          AND (c.expires_at IS NULL OR c.expires_at > v_now)
          AND c.credential_id IN (SELECT o.credential_id FROM public.gov_oauth_codes o
                                  WHERE o.client_id=v_code.client_id AND o.credential_id IS NOT NULL);
    IF v_replaced <> '[]'::jsonb THEN
        UPDATE public.gov_scopes SET auth_epoch=auth_epoch+1 WHERE scope_id=v_code.scope_id
            RETURNING auth_epoch INTO v_epoch;
        UPDATE public.gov_credentials SET revoked_at=clock_timestamp()
            WHERE scope_id=v_code.scope_id
              AND credential_id IN (SELECT value::uuid FROM jsonb_array_elements_text(v_replaced));
    END IF;
    INSERT INTO public.gov_credentials(credential_id,scope_id,principal_id,credential_digest,label,access_level,
                                      expires_at,issued_to,purpose)
        VALUES (v_credential,v_code.scope_id,v_code.principal_id,p_credential_digest,'remote-mcp',
                v_link.access_level,NULL,v_issued_to,'tkos-world 远程 MCP 登录');
    INSERT INTO public.gov_protocol_control_events(scope_id,event_type,detail,actor)
        VALUES (v_code.scope_id,'credential_login_issued',jsonb_build_object('credential_id',v_credential,
            'principal_id',v_code.principal_id,'account_id',v_code.account_id,'client_id',v_code.client_id,
            'issued_to',v_issued_to,'access_level',v_link.access_level,'expires_at',NULL::timestamptz,
            'replaced_credential_ids',v_replaced,'auth_epoch',v_epoch),'login-oauth');
    PERFORM public.gov_login_open(NULL);
    UPDATE public.gov_oauth_codes SET used_at=v_now, credential_id=v_credential WHERE code_digest=p_code_digest;
    RETURN jsonb_build_object('credential_id',v_credential,'expires_at',NULL::numeric,
        'access_level',v_link.access_level);
END
$$;
