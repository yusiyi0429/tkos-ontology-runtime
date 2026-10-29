-- One long-lived OAuth client per device (ADR-0017 follow-up): RFC 8252
-- section 7.3 loopback redirects, a new login through a client ends that
-- person's earlier credential from the same client, and RFC 7009 token
-- revocation by the holder.
--
-- The client a credential was issued to is already recorded: gov_oauth_codes
-- keeps client_id and, once spent, credential_id (set in the exchange that
-- inserts the credential; spent codes are never deleted). Credentials the
-- control plane or an invitation issued have no code row and are untouched.

-- Redirect check for the login page's authorization code, same rule as
-- oauth_routes.loopback_redirect_matches on the raw strings: exact match, or
-- both are http://127.0.0.1 / http://[::1] with the same host and the same
-- text after the port, whatever the ports are (1-65535, no leading zero, or
-- none). localhost is not relaxed. Always true or false, never NULL: no
-- registered redirect_uris (the key absent, JSON null, not an array) is false.
CREATE FUNCTION gov_oauth_redirect_ok(p_registered jsonb, p_uri text) RETURNS boolean
LANGUAGE sql IMMUTABLE SET search_path=pg_catalog AS $$
    SELECT CASE WHEN jsonb_typeof(p_registered) IS DISTINCT FROM 'array' OR p_uri IS NULL THEN false
                ELSE COALESCE(p_registered ? p_uri OR EXISTS (
        SELECT 1 FROM jsonb_array_elements_text(p_registered) AS registered(uri)
        WHERE substring(registered.uri FROM '^http://(127[.]0[.]0[.]1|[[]::1[]])(?::(?:6553[0-5]|655[0-2][0-9]|65[0-4][0-9]{2}|6[0-4][0-9]{3}|[1-5][0-9]{4}|[1-9][0-9]{0,3}))?[/?#]')
              = substring(p_uri FROM '^http://(127[.]0[.]0[.]1|[[]::1[]])(?::(?:6553[0-5]|655[0-2][0-9]|65[0-4][0-9]{2}|6[0-4][0-9]{3}|[1-5][0-9]{4}|[1-9][0-9]{0,3}))?[/?#]')
          AND substring(registered.uri FROM '^http://(?:127[.]0[.]0[.]1|[[]::1[]])(?::(?:6553[0-5]|655[0-2][0-9]|65[0-4][0-9]{2}|6[0-4][0-9]{3}|[1-5][0-9]{4}|[1-9][0-9]{0,3}))?([/?#].*)$')
              = substring(p_uri FROM '^http://(?:127[.]0[.]0[.]1|[[]::1[]])(?::(?:6553[0-5]|655[0-2][0-9]|65[0-4][0-9]{2}|6[0-4][0-9]{3}|[1-5][0-9]{4}|[1-9][0-9]{0,3}))?([/?#].*)$')), false)
           END
$$;

-- The exchange may now read and revoke this person's credentials in the
-- scope it opened; it can only set revoked_at on a credential that has none,
-- never clear or move it.
CREATE POLICY gov_credentials_login_read ON gov_credentials FOR SELECT
    USING (gov_login_service_on() AND gov_scope_matches(scope_id));
CREATE POLICY gov_credentials_login_revoke ON gov_credentials FOR UPDATE
    USING (gov_login_service_on() AND gov_scope_matches(scope_id) AND revoked_at IS NULL)
    WITH CHECK (gov_login_service_on() AND gov_scope_matches(scope_id) AND revoked_at IS NOT NULL);
CREATE POLICY gov_control_events_login_revoke ON gov_protocol_control_events FOR INSERT
    WITH CHECK (gov_login_service_on() AND gov_scope_matches(scope_id) AND event_type='credential_revoked');
CREATE INDEX ix_gov_oauth_codes_client_credential ON gov_oauth_codes(client_id, credential_id)
    WHERE credential_id IS NOT NULL;

-- 0044's entry point; only the redirect check changed.
CREATE OR REPLACE FUNCTION gov_oauth_authorize(p_ticket_digest text, p_scope_id uuid, p_client_id text, p_redirect_uri text,
                                    p_redirect_explicit boolean, p_code_challenge text, p_resource text,
                                    p_code_digest text) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE v_ticket public.gov_login_tickets%ROWTYPE; v_link public.gov_login_account_principals%ROWTYPE;
        v_client public.gov_oauth_clients%ROWTYPE; v_now timestamptz := clock_timestamp();
        v_expires timestamptz := clock_timestamp()+interval '5 minutes';
BEGIN
    PERFORM public.gov_login_open(NULL);
    IF (p_ticket_digest ~ '^[0-9a-f]{64}$' AND p_code_digest ~ '^[0-9a-f]{64}$') IS NOT TRUE THEN
        RETURN jsonb_build_object('error','LOGIN_EXPIRED');
    END IF;
    SELECT * INTO v_ticket FROM public.gov_login_tickets WHERE ticket_digest=p_ticket_digest FOR UPDATE;
    IF NOT FOUND OR v_ticket.used_at IS NOT NULL OR v_ticket.expires_at <= v_now THEN
        RETURN jsonb_build_object('error','LOGIN_EXPIRED');
    END IF;
    UPDATE public.gov_login_tickets SET used_at=v_now WHERE ticket_digest=p_ticket_digest;
    SELECT * INTO v_client FROM public.gov_oauth_clients WHERE client_id=p_client_id;
    IF NOT FOUND OR public.gov_oauth_redirect_ok(v_client.client_info->'redirect_uris', p_redirect_uri) IS NOT TRUE THEN
        RETURN jsonb_build_object('error','CLIENT_UNAVAILABLE');
    END IF;
    SELECT * INTO v_link FROM public.gov_login_account_principals
        WHERE account_id=v_ticket.account_id AND scope_id=p_scope_id;
    IF NOT FOUND OR NOT public.gov_login_person_ok(v_link.scope_id, v_link.principal_id) THEN
        RETURN jsonb_build_object('error','SCOPE_UNAVAILABLE');
    END IF;
    PERFORM public.gov_login_open(NULL);
    DELETE FROM public.gov_oauth_codes WHERE used_at IS NULL AND expires_at < v_now-interval '1 day';
    INSERT INTO public.gov_oauth_codes(code_digest,client_id,account_id,scope_id,principal_id,redirect_uri,
                                       redirect_uri_explicit,code_challenge,resource,expires_at)
        VALUES (p_code_digest,p_client_id,v_ticket.account_id,v_link.scope_id,v_link.principal_id,p_redirect_uri,
                p_redirect_explicit,p_code_challenge,p_resource,v_expires);
    RETURN jsonb_build_object('expires_at',extract(epoch FROM v_expires));
END
$$;

-- 0044's entry point. A new credential for the person, valid 90 days; their
-- current credentials from earlier logins through the same client are
-- revoked in the same transaction (rows kept), after auth_epoch moves like
-- the control plane's revoke-credential. Other clients' credentials and
-- those the control plane issued stay as they are. The scope lock taken
-- before serialises concurrent exchanges: the later one revokes the earlier.
CREATE OR REPLACE FUNCTION gov_oauth_exchange(p_code_digest text, p_client_id text, p_credential_digest text,
                                              p_issued_to text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE v_code public.gov_oauth_codes%ROWTYPE; v_link public.gov_login_account_principals%ROWTYPE;
        v_now timestamptz; v_expires timestamptz; v_credential uuid := gen_random_uuid();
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
    v_expires := v_now+interval '90 days';
    INSERT INTO public.gov_credentials(credential_id,scope_id,principal_id,credential_digest,label,access_level,
                                      expires_at,issued_to,purpose)
        VALUES (v_credential,v_code.scope_id,v_code.principal_id,p_credential_digest,'remote-mcp',
                v_link.access_level,v_expires,v_issued_to,'tkos-world 远程 MCP 登录');
    INSERT INTO public.gov_protocol_control_events(scope_id,event_type,detail,actor)
        VALUES (v_code.scope_id,'credential_login_issued',jsonb_build_object('credential_id',v_credential,
            'principal_id',v_code.principal_id,'account_id',v_code.account_id,'client_id',v_code.client_id,
            'issued_to',v_issued_to,'access_level',v_link.access_level,'expires_at',v_expires,
            'replaced_credential_ids',v_replaced,'auth_epoch',v_epoch),'login-oauth');
    PERFORM public.gov_login_open(NULL);
    UPDATE public.gov_oauth_codes SET used_at=v_now, credential_id=v_credential WHERE code_digest=p_code_digest;
    RETURN jsonb_build_object('credential_id',v_credential,'expires_at',extract(epoch FROM v_expires),
        'access_level',v_link.access_level);
END
$$;

-- RFC 7009: the holder presents its token through the client it was issued
-- to. Only that one credential is revoked, as the control plane's
-- revoke-credential does it (scope lock, auth_epoch first, revoked_at, a
-- credential_revoked event). Unknown, already revoked, control-plane or
-- another client's credentials answer revoked=false and change nothing; the
-- HTTP endpoint answers 200 either way.
CREATE FUNCTION gov_oauth_revoke(p_credential_digest text, p_client_id text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE v_credential public.gov_credentials%ROWTYPE; v_epoch bigint; v_revoked timestamptz;
BEGIN
    PERFORM public.gov_login_open(NULL);
    IF (p_credential_digest ~ '^[0-9a-f]{64}$') IS NOT TRUE OR p_client_id IS NULL THEN
        RETURN jsonb_build_object('revoked',false);
    END IF;
    -- The presented token's own row, visible the way authentication sees it.
    PERFORM set_config('app.governed_credential_digest',p_credential_digest,true);
    SELECT * INTO v_credential FROM public.gov_credentials WHERE credential_digest=p_credential_digest;
    IF NOT FOUND OR v_credential.revoked_at IS NOT NULL OR NOT EXISTS (
        SELECT 1 FROM public.gov_oauth_codes
        WHERE credential_id=v_credential.credential_id AND client_id=p_client_id) THEN
        RETURN jsonb_build_object('revoked',false);
    END IF;
    PERFORM public.gov_login_open(v_credential.scope_id);
    PERFORM 1 FROM public.gov_scopes WHERE scope_id=v_credential.scope_id FOR UPDATE;
    SELECT * INTO v_credential FROM public.gov_credentials
        WHERE credential_id=v_credential.credential_id AND revoked_at IS NULL FOR UPDATE;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('revoked',false);
    END IF;
    UPDATE public.gov_scopes SET auth_epoch=auth_epoch+1 WHERE scope_id=v_credential.scope_id
        RETURNING auth_epoch INTO v_epoch;
    UPDATE public.gov_credentials SET revoked_at=clock_timestamp() WHERE credential_id=v_credential.credential_id
        RETURNING revoked_at INTO v_revoked;
    INSERT INTO public.gov_protocol_control_events(scope_id,event_type,detail,actor)
        VALUES (v_credential.scope_id,'credential_revoked',jsonb_build_object(
            'credential_id',v_credential.credential_id,'principal_id',v_credential.principal_id,
            'auth_epoch',v_epoch,'client_id',p_client_id,
            'reason','Revoked by its holder through OAuth token revocation (RFC 7009).'),'login-oauth');
    RETURN jsonb_build_object('revoked',true,'credential_id',v_credential.credential_id,
        'revoked_at',extract(epoch FROM v_revoked));
END
$$;

-- No PUBLIC execution; release grants gov_oauth_revoke to the API role.
-- CREATE OR REPLACE keeps 0044's grants on the two replaced entry points.
REVOKE ALL ON FUNCTION gov_oauth_redirect_ok(jsonb,text), gov_oauth_revoke(text,text) FROM PUBLIC;
