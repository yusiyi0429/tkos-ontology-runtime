-- ADR-0023: "log in with Feishu" beside email + password on the world login
-- page. Feishu replaces only the password check: a verified Feishu identity
-- (tenant_key, union_id) gets the same one-time ticket and the same scope list
-- as a correct password; scope choice, consent, codes and credentials are 0044,
-- 0056 and 0057 unchanged.
--
-- An account can now have no password (created for Feishu only). The three
-- password entry points are made safe for that first, before the columns
-- become nullable: with NULL, 0044's "digest <> stored" is NULL, not true, so
-- any key would have counted as correct.

-- Unknown email and an account without a password get the same decoy.
CREATE OR REPLACE FUNCTION gov_login_salt(p_email text) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE v_email text := lower(btrim(COALESCE(p_email,''))); v_row public.gov_login_accounts%ROWTYPE; v_key text;
BEGIN
    PERFORM public.gov_login_open(NULL);
    SELECT * INTO v_row FROM public.gov_login_accounts WHERE email=v_email;
    IF FOUND AND v_row.password_salt IS NOT NULL AND v_row.password_params IS NOT NULL THEN
        RETURN jsonb_build_object('salt',v_row.password_salt,'params',v_row.password_params);
    END IF;
    SELECT decoy_salt_key INTO v_key FROM public.gov_login_secrets;
    RETURN jsonb_build_object('salt',left(encode(sha256(convert_to(v_key||':'||v_email,'UTF8')),'hex'),32),
                              'params','scrypt:17:8:1');
END
$$;

-- The ticket and the scopes the person can enter now: shared by the password
-- and the Feishu check. Internal; only the entry points (same owner) call it.
CREATE FUNCTION gov_login_issue_ticket(p_account_id uuid, p_ticket_digest text) RETURNS jsonb LANGUAGE plpgsql
SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE v_now timestamptz := clock_timestamp(); v_link record; v_scopes jsonb := '[]'::jsonb;
        v_tenant text; v_name text;
BEGIN
    FOR v_link IN SELECT * FROM public.gov_login_account_principals WHERE account_id=p_account_id
                  ORDER BY linked_at LOOP
        IF public.gov_login_person_ok(v_link.scope_id, v_link.principal_id) THEN
            SELECT tenant_id INTO v_tenant FROM public.gov_scopes WHERE scope_id=v_link.scope_id;
            SELECT display_name INTO v_name FROM public.gov_principals
                WHERE scope_id=v_link.scope_id AND principal_id=v_link.principal_id;
            v_scopes := v_scopes || jsonb_build_object('scope_id',v_link.scope_id,'tenant_id',v_tenant,
                                                       'display_name',v_name,'access_level',v_link.access_level);
        END IF;
    END LOOP;
    PERFORM public.gov_login_open(NULL);
    DELETE FROM public.gov_login_tickets WHERE expires_at < v_now-interval '1 day';
    INSERT INTO public.gov_login_tickets(ticket_digest,account_id,expires_at)
        VALUES (p_ticket_digest,p_account_id,v_now+interval '10 minutes');
    RETURN jsonb_build_object('scopes',v_scopes);
END
$$;

-- 0044's check. An account without a password answers LOGIN_FAILED for every
-- key and does not count toward the lock, the same as an unknown email.
CREATE OR REPLACE FUNCTION gov_login_check(p_email text, p_key text, p_requester_digest text, p_ticket_digest text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE v_account public.gov_login_accounts%ROWTYPE; v_now timestamptz := clock_timestamp();
BEGIN
    PERFORM public.gov_login_open(NULL);
    IF (p_key ~ '^[0-9a-f]{64}$' AND p_requester_digest ~ '^[0-9a-f]{64}$' AND p_ticket_digest ~ '^[0-9a-f]{64}$')
       IS NOT TRUE THEN
        RETURN jsonb_build_object('error','LOGIN_FAILED');
    END IF;
    IF public.gov_login_limited(p_requester_digest) THEN
        RETURN jsonb_build_object('error','LOGIN_RATE_LIMITED');
    END IF;
    SELECT * INTO v_account FROM public.gov_login_accounts WHERE email=lower(btrim(COALESCE(p_email,''))) FOR UPDATE;
    IF NOT FOUND OR v_account.disabled_at IS NOT NULL OR v_account.locked_until > v_now
       OR v_account.password_key_digest IS NULL THEN
        RETURN jsonb_build_object('error','LOGIN_FAILED');
    END IF;
    IF public.gov_login_key_digest(p_key) IS DISTINCT FROM v_account.password_key_digest THEN
        UPDATE public.gov_login_accounts SET
            failed_attempts=CASE WHEN failed_attempts+1 >= 10 THEN 0 ELSE failed_attempts+1 END,
            locked_until=CASE WHEN failed_attempts+1 >= 10 THEN v_now+interval '15 minutes' ELSE locked_until END
            WHERE account_id=v_account.account_id;
        RETURN jsonb_build_object('error','LOGIN_FAILED');
    END IF;
    UPDATE public.gov_login_accounts SET failed_attempts=0, locked_until=NULL WHERE account_id=v_account.account_id;
    RETURN public.gov_login_issue_ticket(v_account.account_id, p_ticket_digest);
END
$$;

-- 0044's change. The check above already refuses an account without a
-- password; the update only touches an account that has one.
CREATE OR REPLACE FUNCTION gov_login_change_password(p_email text, p_key text, p_new_salt text, p_new_params text,
                                                     p_new_key text, p_requester_digest text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE v_check jsonb; v_ticket text := encode(sha256(convert_to(gen_random_uuid()::text,'UTF8')),'hex');
BEGIN
    IF (p_new_salt ~ '^[0-9a-f]{32}$' AND p_new_key ~ '^[0-9a-f]{64}$'
        AND p_new_params ~ '^scrypt:[0-9]{1,2}:[0-9]{1,2}:[0-9]{1,2}$') IS NOT TRUE THEN
        RETURN jsonb_build_object('error','LOGIN_FAILED');
    END IF;
    v_check := public.gov_login_check(p_email,p_key,p_requester_digest,v_ticket);
    IF v_check ? 'error' THEN
        RETURN v_check;
    END IF;
    PERFORM public.gov_login_open(NULL);
    UPDATE public.gov_login_tickets SET used_at=clock_timestamp() WHERE ticket_digest=v_ticket;
    UPDATE public.gov_login_accounts SET password_salt=p_new_salt, password_params=p_new_params,
        password_key_digest=public.gov_login_key_digest(p_new_key), password_set_at=clock_timestamp()
        WHERE email=lower(btrim(p_email)) AND password_key_digest IS NOT NULL;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('error','LOGIN_FAILED');
    END IF;
    RETURN jsonb_build_object('changed',true);
END
$$;

-- Only now: the password columns may be empty, all four together.
ALTER TABLE gov_login_accounts
    ALTER COLUMN password_salt DROP NOT NULL,
    ALTER COLUMN password_params DROP NOT NULL,
    ALTER COLUMN password_key_digest DROP NOT NULL,
    ALTER COLUMN password_set_at DROP NOT NULL,
    ADD CONSTRAINT ck_gov_login_accounts_password_whole CHECK (
        (password_salt IS NULL) = (password_key_digest IS NULL)
        AND (password_params IS NULL) = (password_key_digest IS NULL)
        AND (password_set_at IS NULL) = (password_key_digest IS NULL));

-- One Feishu identity per account and one account per Feishu identity. After
-- the first match the identity alone finds the account; the email is not
-- looked at again.
CREATE TABLE gov_login_feishu_links (
    tenant_key text NOT NULL CHECK (length(tenant_key) BETWEEN 1 AND 200),
    union_id text NOT NULL CHECK (length(union_id) BETWEEN 1 AND 200),
    account_id uuid NOT NULL UNIQUE REFERENCES gov_login_accounts(account_id),
    linked_via text NOT NULL CHECK (linked_via IN ('enterprise_email','control_plane')),
    linked_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (tenant_key, union_id)
);

-- Between /oauth/feishu/start and the callback: the Agent's pending
-- authorization request, keyed by the digest of the Feishu state. One use,
-- ten minutes.
CREATE TABLE gov_login_feishu_states (
    state_digest text PRIMARY KEY CHECK (state_digest ~ '^[0-9a-f]{64}$'),
    pending jsonb NOT NULL CHECK (jsonb_typeof(pending) = 'object'),
    expires_at timestamptz NOT NULL,
    used_at timestamptz
);

DO $feishu_rls$
DECLARE target text;
BEGIN
    FOREACH target IN ARRAY ARRAY['gov_login_feishu_links','gov_login_feishu_states']
    LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', target);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', target);
        EXECUTE format('CREATE POLICY %I ON %I USING (gov_login_service_on() OR gov_control_plane_on())'
                       ' WITH CHECK (gov_login_service_on() OR gov_control_plane_on())', target || '_login', target);
    END LOOP;
END
$feishu_rls$;

CREATE POLICY gov_control_events_login_feishu ON gov_protocol_control_events FOR INSERT
    WITH CHECK (gov_login_service_on() AND gov_scope_matches(scope_id) AND event_type='login_feishu_linked');

-- Anonymous: limited per requester bucket like the login form; spent and
-- expired rows are cleared on every call.
CREATE FUNCTION gov_login_feishu_start(p_state_digest text, p_pending jsonb, p_requester_digest text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE v_now timestamptz := clock_timestamp();
BEGIN
    PERFORM public.gov_login_open(NULL);
    IF (p_state_digest ~ '^[0-9a-f]{64}$' AND p_requester_digest ~ '^[0-9a-f]{64}$'
        AND jsonb_typeof(p_pending) = 'object' AND pg_column_size(p_pending) <= 16384) IS NOT TRUE THEN
        RETURN jsonb_build_object('error','LOGIN_EXPIRED');
    END IF;
    IF public.gov_login_limited(p_requester_digest) THEN
        RETURN jsonb_build_object('error','LOGIN_RATE_LIMITED');
    END IF;
    DELETE FROM public.gov_login_feishu_states WHERE expires_at < v_now OR used_at IS NOT NULL;
    INSERT INTO public.gov_login_feishu_states(state_digest,pending,expires_at)
        VALUES (p_state_digest,p_pending,v_now+interval '10 minutes');
    RETURN jsonb_build_object('expires_at',extract(epoch FROM v_now+interval '10 minutes'));
END
$$;

-- The callback, before the API asks Feishu: limited per requester bucket, and
-- only a live state from start gets through, so a forged cookie and state pair
-- does not make the server call Feishu. Spends nothing.
CREATE FUNCTION gov_login_feishu_open(p_state_digest text, p_requester_digest text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
BEGIN
    PERFORM public.gov_login_open(NULL);
    IF (p_state_digest ~ '^[0-9a-f]{64}$' AND p_requester_digest ~ '^[0-9a-f]{64}$') IS NOT TRUE THEN
        RETURN jsonb_build_object('error','LOGIN_EXPIRED');
    END IF;
    IF public.gov_login_limited(p_requester_digest) THEN
        RETURN jsonb_build_object('error','LOGIN_RATE_LIMITED');
    END IF;
    IF NOT EXISTS (SELECT 1 FROM public.gov_login_feishu_states WHERE state_digest=p_state_digest
                   AND used_at IS NULL AND expires_at > clock_timestamp()) THEN
        RETURN jsonb_build_object('error','LOGIN_EXPIRED');
    END IF;
    RETURN jsonb_build_object('open',true);
END
$$;

-- The callback. The API has verified the Feishu identity with the App Secret
-- (the database cannot); this spends the state from start and returns its
-- pending request with either a ticket or an error. p_failure is set when
-- Feishu itself refused or failed: the state is still spent.
-- Finding the account: the linked identity; otherwise, once, an
-- @example.com enterprise email equal to an account's email, linked here
-- when the account is not linked yet and is connected to at least one scope
-- (the audit event needs a scope). Never creates an account or a person.
CREATE FUNCTION gov_login_feishu(p_state_digest text, p_failure text, p_tenant_key text, p_union_id text,
                                 p_enterprise_email text, p_ticket_digest text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE v_state public.gov_login_feishu_states%ROWTYPE; v_account public.gov_login_accounts%ROWTYPE;
        v_now timestamptz := clock_timestamp(); v_link record;
        v_email text := lower(btrim(COALESCE(p_enterprise_email,''))); v_linked integer;
BEGIN
    PERFORM public.gov_login_open(NULL);
    IF (p_state_digest ~ '^[0-9a-f]{64}$' AND p_ticket_digest ~ '^[0-9a-f]{64}$') IS NOT TRUE THEN
        RETURN jsonb_build_object('error','LOGIN_EXPIRED');
    END IF;
    SELECT * INTO v_state FROM public.gov_login_feishu_states WHERE state_digest=p_state_digest FOR UPDATE;
    IF NOT FOUND OR v_state.used_at IS NOT NULL OR v_state.expires_at <= v_now THEN
        RETURN jsonb_build_object('error','LOGIN_EXPIRED');
    END IF;
    UPDATE public.gov_login_feishu_states SET used_at=v_now WHERE state_digest=p_state_digest;
    IF p_failure IS NOT NULL THEN
        RETURN jsonb_build_object('error',CASE WHEN p_failure IN ('FEISHU_UNAVAILABLE','FEISHU_REFUSED','FEISHU_OTHER_TENANT')
                                               THEN p_failure ELSE 'FEISHU_UNAVAILABLE' END,
                                  'pending',v_state.pending);
    END IF;
    IF (length(p_tenant_key) BETWEEN 1 AND 200 AND length(p_union_id) BETWEEN 1 AND 200) IS NOT TRUE THEN
        RETURN jsonb_build_object('error','FEISHU_UNAVAILABLE','pending',v_state.pending);
    END IF;
    SELECT a.* INTO v_account FROM public.gov_login_feishu_links l
        JOIN public.gov_login_accounts a ON a.account_id=l.account_id
        WHERE l.tenant_key=p_tenant_key AND l.union_id=p_union_id FOR UPDATE OF a;
    IF NOT FOUND AND v_email LIKE '%_@example.com' THEN
        SELECT * INTO v_account FROM public.gov_login_accounts a WHERE a.email=v_email
            AND NOT EXISTS (SELECT 1 FROM public.gov_login_feishu_links l WHERE l.account_id=a.account_id)
            AND EXISTS (SELECT 1 FROM public.gov_login_account_principals p WHERE p.account_id=a.account_id)
            FOR UPDATE;
        IF FOUND AND v_account.disabled_at IS NULL THEN
            -- A concurrent first login of the same identity or account wins the
            -- unique keys; this one then goes by what that one linked.
            INSERT INTO public.gov_login_feishu_links(tenant_key,union_id,account_id,linked_via)
                VALUES (p_tenant_key,p_union_id,v_account.account_id,'enterprise_email') ON CONFLICT DO NOTHING;
            GET DIAGNOSTICS v_linked = ROW_COUNT;
            IF v_linked = 0 THEN
                SELECT a.* INTO v_account FROM public.gov_login_feishu_links l
                    JOIN public.gov_login_accounts a ON a.account_id=l.account_id
                    WHERE l.tenant_key=p_tenant_key AND l.union_id=p_union_id;
            END IF;
            FOR v_link IN SELECT scope_id, principal_id FROM public.gov_login_account_principals
                          WHERE account_id=v_account.account_id AND v_linked > 0 LOOP
                PERFORM public.gov_login_open(v_link.scope_id);
                INSERT INTO public.gov_protocol_control_events(scope_id,event_type,detail,actor)
                    VALUES (v_link.scope_id,'login_feishu_linked',jsonb_build_object('account_id',v_account.account_id,
                        'principal_id',v_link.principal_id,'tenant_key',p_tenant_key,'union_id',p_union_id,
                        'linked_via','enterprise_email'),'login-feishu');
            END LOOP;
            PERFORM public.gov_login_open(NULL);
        END IF;
    END IF;
    IF v_account.account_id IS NULL THEN
        RETURN jsonb_build_object('error','FEISHU_NOT_LINKED','pending',v_state.pending);
    END IF;
    IF v_account.disabled_at IS NOT NULL THEN
        RETURN jsonb_build_object('error','ACCOUNT_DISABLED','pending',v_state.pending);
    END IF;
    RETURN public.gov_login_issue_ticket(v_account.account_id, p_ticket_digest)
        || jsonb_build_object('pending',v_state.pending);
END
$$;

REVOKE ALL ON FUNCTION gov_login_issue_ticket(uuid,text), gov_login_feishu_start(text,jsonb,text),
    gov_login_feishu_open(text,text), gov_login_feishu(text,text,text,text,text,text) FROM PUBLIC;
