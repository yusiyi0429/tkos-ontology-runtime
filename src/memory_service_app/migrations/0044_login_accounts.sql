-- ADR-0017 (#262): email + password login for the world-hosted remote MCP.
-- world is its own OAuth authorization server. Passwords are stretched with
-- scrypt in the API process; the database stores only the salt, the scrypt
-- parameters and SHA-256 of the derived key, and compares SHA-256 of the key
-- the API sends. So the API role still cannot mint a credential without a
-- secret the person knows: every entry point below is SECURITY DEFINER and
-- checks that secret (or a one-time invite, ticket or authorization code
-- that came from it) inside one transaction. Tables are cross-scope; their
-- rows are visible only to these entry points (owner + app.login_service).

ALTER TABLE gov_credential_invites
    ADD COLUMN email text CHECK (email = lower(btrim(email)) AND length(email) BETWEEN 3 AND 254
                                 AND email ~ '^[^@[:space:]]+@[^@[:space:]]+$'),
    ADD COLUMN account_set_at timestamptz;

CREATE TABLE gov_login_accounts (
    account_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    email text NOT NULL UNIQUE CHECK (email = lower(btrim(email)) AND length(email) BETWEEN 3 AND 254
                                      AND email ~ '^[^@[:space:]]+@[^@[:space:]]+$'),
    password_salt text NOT NULL CHECK (password_salt ~ '^[0-9a-f]{32}$'),
    password_params text NOT NULL CHECK (password_params ~ '^scrypt:[0-9]{1,2}:[0-9]{1,2}:[0-9]{1,2}$'),
    password_key_digest text NOT NULL CHECK (password_key_digest ~ '^[0-9a-f]{64}$'),
    failed_attempts integer NOT NULL DEFAULT 0 CHECK (failed_attempts BETWEEN 0 AND 10),
    locked_until timestamptz,
    disabled_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    password_set_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

-- One person per account per scope; a principal belongs to one account.
CREATE TABLE gov_login_account_principals (
    scope_id uuid NOT NULL,
    principal_id uuid NOT NULL,
    account_id uuid NOT NULL REFERENCES gov_login_accounts(account_id),
    access_level text NOT NULL CHECK (access_level IN ('full','read')),
    linked_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (scope_id, principal_id),
    UNIQUE (account_id, scope_id),
    FOREIGN KEY (scope_id, principal_id) REFERENCES gov_principals(scope_id, principal_id)
);

-- Between a correct password and the scope choice: one use, ten minutes.
CREATE TABLE gov_login_tickets (
    ticket_digest text PRIMARY KEY CHECK (ticket_digest ~ '^[0-9a-f]{64}$'),
    account_id uuid NOT NULL REFERENCES gov_login_accounts(account_id),
    expires_at timestamptz NOT NULL,
    used_at timestamptz
);

CREATE TABLE gov_oauth_clients (
    client_id text PRIMARY KEY CHECK (length(client_id) BETWEEN 1 AND 200),
    client_info jsonb NOT NULL CHECK (jsonb_typeof(client_info) = 'object'),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE gov_oauth_codes (
    code_digest text PRIMARY KEY CHECK (code_digest ~ '^[0-9a-f]{64}$'),
    client_id text NOT NULL REFERENCES gov_oauth_clients(client_id),
    account_id uuid NOT NULL REFERENCES gov_login_accounts(account_id),
    scope_id uuid NOT NULL,
    principal_id uuid NOT NULL,
    redirect_uri text NOT NULL,
    redirect_uri_explicit boolean NOT NULL,
    code_challenge text NOT NULL CHECK (code_challenge ~ '^[A-Za-z0-9_-]{43}$'),
    resource text,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    expires_at timestamptz NOT NULL,
    used_at timestamptz,
    credential_id uuid REFERENCES gov_credentials(credential_id),
    FOREIGN KEY (scope_id, principal_id) REFERENCES gov_principals(scope_id, principal_id),
    CHECK ((used_at IS NULL) = (credential_id IS NULL))
);

-- Key for the decoy salt of an unknown email, so the salt does not tell
-- whether an account exists.
CREATE TABLE gov_login_secrets (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    decoy_salt_key text NOT NULL
);
INSERT INTO gov_login_secrets(decoy_salt_key)
    VALUES (replace(gen_random_uuid()::text || gen_random_uuid()::text, '-', ''));

CREATE FUNCTION gov_login_service_on() RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT current_setting('app.login_service',true) IS NOT DISTINCT FROM 'on'
       AND current_user = (SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname=current_database())
$$;

DO $login_rls$
DECLARE target text;
BEGIN
    FOREACH target IN ARRAY ARRAY['gov_login_accounts','gov_login_account_principals','gov_login_tickets',
                                  'gov_oauth_clients','gov_oauth_codes','gov_login_secrets']
    LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', target);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', target);
        EXECUTE format('CREATE POLICY %I ON %I USING (gov_login_service_on() OR gov_control_plane_on())'
                       ' WITH CHECK (gov_login_service_on() OR gov_control_plane_on())', target || '_login', target);
    END LOOP;
END
$login_rls$;

CREATE POLICY gov_invites_login ON gov_credential_invites
    USING (gov_login_service_on()) WITH CHECK (gov_login_service_on());
CREATE POLICY runtime_claim_limits_login ON runtime_credential_claim_limits
    USING (gov_login_service_on()) WITH CHECK (gov_login_service_on());
CREATE POLICY gov_credentials_login ON gov_credentials FOR INSERT
    WITH CHECK (gov_login_service_on() AND gov_scope_matches(scope_id));
CREATE POLICY gov_control_events_login ON gov_protocol_control_events FOR INSERT
    WITH CHECK (gov_login_service_on() AND gov_scope_matches(scope_id)
                AND event_type IN ('login_account_set','credential_login_issued'));

-- Internal helpers: no PUBLIC execute; only the entry points (same owner) call them.
CREATE FUNCTION gov_login_open(p_scope uuid) RETURNS void LANGUAGE plpgsql
SET search_path=pg_catalog,public,pg_temp AS $$
BEGIN
    PERFORM set_config('app.login_service','on',true);
    PERFORM set_config('app.runtime_write_capability','tkos-runtime-a1',true);
    PERFORM set_config('app.governed_scope_id',COALESCE(p_scope::text,''),true);
END
$$;

-- 10 attempts a minute per requester bucket, shared with invitation claims'
-- table under distinct digests. True when this attempt is over the limit.
CREATE FUNCTION gov_login_limited(p_requester_digest text) RETURNS boolean LANGUAGE plpgsql
SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE v_attempts integer; v_now timestamptz := clock_timestamp();
BEGIN
    DELETE FROM public.runtime_credential_claim_limits WHERE window_started_at < v_now-interval '1 hour';
    INSERT INTO public.runtime_credential_claim_limits AS bucket VALUES (p_requester_digest,v_now,1)
    ON CONFLICT(requester_digest) DO UPDATE SET
        attempts=CASE WHEN bucket.window_started_at <= v_now-interval '1 minute' THEN 1
                      ELSE LEAST(bucket.attempts+1,11) END,
        window_started_at=CASE WHEN bucket.window_started_at <= v_now-interval '1 minute' THEN v_now
                               ELSE bucket.window_started_at END
    RETURNING attempts INTO v_attempts;
    RETURN v_attempts > 10;
END
$$;

-- A person may log into a scope while they are an active human with a role in force there.
CREATE FUNCTION gov_login_person_ok(p_scope uuid, p_principal uuid) RETURNS boolean LANGUAGE plpgsql
SET search_path=pg_catalog,public,pg_temp AS $$
BEGIN
    PERFORM public.gov_login_open(p_scope);
    RETURN EXISTS (SELECT 1 FROM public.gov_principals WHERE scope_id=p_scope AND principal_id=p_principal
                    AND active AND principal_type='human')
       AND EXISTS (SELECT 1 FROM public.gov_role_assignments WHERE scope_id=p_scope AND principal_id=p_principal
                    AND active AND valid_from <= clock_timestamp()
                    AND (valid_to IS NULL OR valid_to > clock_timestamp()));
END
$$;

CREATE FUNCTION gov_login_key_digest(p_key text) RETURNS text LANGUAGE sql IMMUTABLE AS $$
    SELECT encode(sha256(decode(p_key,'hex')),'hex')
$$;

-- Salt and parameters for an email: the account's, or a stable decoy.
CREATE FUNCTION gov_login_salt(p_email text) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE v_email text := lower(btrim(COALESCE(p_email,''))); v_row public.gov_login_accounts%ROWTYPE; v_key text;
BEGIN
    PERFORM public.gov_login_open(NULL);
    SELECT * INTO v_row FROM public.gov_login_accounts WHERE email=v_email;
    IF FOUND THEN
        RETURN jsonb_build_object('salt',v_row.password_salt,'params',v_row.password_params);
    END IF;
    SELECT decoy_salt_key INTO v_key FROM public.gov_login_secrets;
    RETURN jsonb_build_object('salt',left(encode(sha256(convert_to(v_key||':'||v_email,'UTF8')),'hex'),32),
                              'params','scrypt:17:8:1');
END
$$;

-- An email-bound invite sets the password (first time, reset, or another
-- scope) and links its person. The invite is spent: expires_at moves to now,
-- so the claim entry point refuses it too.
CREATE FUNCTION gov_login_setup(p_invite_digest text, p_salt text, p_params text, p_key text,
                                p_requester_digest text) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE invitation public.gov_credential_invites%ROWTYPE; v_account public.gov_login_accounts%ROWTYPE;
        v_now timestamptz;
BEGIN
    PERFORM public.gov_login_open(NULL);
    IF (p_invite_digest ~ '^[0-9a-f]{64}$' AND p_requester_digest ~ '^[0-9a-f]{64}$' AND p_salt ~ '^[0-9a-f]{32}$'
        AND p_key ~ '^[0-9a-f]{64}$' AND p_params ~ '^scrypt:[0-9]{1,2}:[0-9]{1,2}:[0-9]{1,2}$') IS NOT TRUE THEN
        RETURN jsonb_build_object('error','INVITE_UNAVAILABLE');
    END IF;
    IF public.gov_login_limited(p_requester_digest) THEN
        RETURN jsonb_build_object('error','LOGIN_RATE_LIMITED');
    END IF;
    SELECT * INTO invitation FROM public.gov_credential_invites WHERE invite_digest=p_invite_digest;
    IF NOT FOUND OR invitation.email IS NULL THEN
        RETURN jsonb_build_object('error','INVITE_UNAVAILABLE');
    END IF;
    PERFORM public.gov_login_open(invitation.scope_id);
    PERFORM 1 FROM public.gov_scopes WHERE scope_id=invitation.scope_id FOR UPDATE;
    SELECT * INTO invitation FROM public.gov_credential_invites WHERE invite_digest=p_invite_digest FOR UPDATE;
    v_now := clock_timestamp();
    IF invitation.claimed_at IS NOT NULL OR invitation.account_set_at IS NOT NULL OR invitation.expires_at <= v_now
       OR NOT public.gov_login_person_ok(invitation.scope_id, invitation.principal_id) THEN
        RETURN jsonb_build_object('error','INVITE_UNAVAILABLE');
    END IF;
    SELECT * INTO v_account FROM public.gov_login_accounts WHERE email=invitation.email FOR UPDATE;
    IF FOUND AND v_account.disabled_at IS NOT NULL THEN
        RETURN jsonb_build_object('error','INVITE_UNAVAILABLE');
    END IF;
    INSERT INTO public.gov_login_accounts AS a(email,password_salt,password_params,password_key_digest)
        VALUES (invitation.email,p_salt,p_params,public.gov_login_key_digest(p_key))
    ON CONFLICT (email) DO UPDATE SET password_salt=EXCLUDED.password_salt, password_params=EXCLUDED.password_params,
        password_key_digest=EXCLUDED.password_key_digest, failed_attempts=0, locked_until=NULL, password_set_at=v_now
    RETURNING * INTO v_account;
    DELETE FROM public.gov_login_account_principals
        WHERE (scope_id=invitation.scope_id AND principal_id=invitation.principal_id)
           OR (scope_id=invitation.scope_id AND account_id=v_account.account_id);
    INSERT INTO public.gov_login_account_principals(scope_id,principal_id,account_id,access_level)
        VALUES (invitation.scope_id,invitation.principal_id,v_account.account_id,invitation.access_level);
    UPDATE public.gov_credential_invites SET account_set_at=v_now, expires_at=v_now WHERE invite_id=invitation.invite_id;
    INSERT INTO public.gov_protocol_control_events(scope_id,event_type,detail,actor)
        VALUES (invitation.scope_id,'login_account_set',jsonb_build_object('invite_id',invitation.invite_id,
            'account_id',v_account.account_id,'principal_id',invitation.principal_id,
            'access_level',invitation.access_level),'login-setup');
    RETURN jsonb_build_object('account_id',v_account.account_id,'email',invitation.email);
END
$$;

-- Correct key: reset the failure count and hand out a ticket plus the scopes
-- the person can enter now. Ten wrong keys in a row lock the account for 15
-- minutes. Unknown email, wrong key and locked account all answer LOGIN_FAILED.
CREATE FUNCTION gov_login_check(p_email text, p_key text, p_requester_digest text, p_ticket_digest text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE v_account public.gov_login_accounts%ROWTYPE; v_now timestamptz := clock_timestamp();
        v_link record; v_scopes jsonb := '[]'::jsonb; v_tenant text; v_name text;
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
    IF NOT FOUND OR v_account.disabled_at IS NOT NULL OR v_account.locked_until > v_now THEN
        RETURN jsonb_build_object('error','LOGIN_FAILED');
    END IF;
    IF public.gov_login_key_digest(p_key) <> v_account.password_key_digest THEN
        UPDATE public.gov_login_accounts SET
            failed_attempts=CASE WHEN failed_attempts+1 >= 10 THEN 0 ELSE failed_attempts+1 END,
            locked_until=CASE WHEN failed_attempts+1 >= 10 THEN v_now+interval '15 minutes' ELSE locked_until END
            WHERE account_id=v_account.account_id;
        RETURN jsonb_build_object('error','LOGIN_FAILED');
    END IF;
    UPDATE public.gov_login_accounts SET failed_attempts=0, locked_until=NULL WHERE account_id=v_account.account_id;
    FOR v_link IN SELECT * FROM public.gov_login_account_principals WHERE account_id=v_account.account_id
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
        VALUES (p_ticket_digest,v_account.account_id,v_now+interval '10 minutes');
    RETURN jsonb_build_object('scopes',v_scopes);
END
$$;

-- Spend a ticket on one scope and record an authorization code for a
-- registered client and one of its registered redirect URIs.
CREATE FUNCTION gov_oauth_authorize(p_ticket_digest text, p_scope_id uuid, p_client_id text, p_redirect_uri text,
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
    IF NOT FOUND OR NOT (COALESCE(v_client.client_info->'redirect_uris','[]'::jsonb) ? p_redirect_uri) THEN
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

-- What the token endpoint needs to check before exchanging (unused codes only).
CREATE FUNCTION gov_oauth_code(p_code_digest text) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE v_code public.gov_oauth_codes%ROWTYPE;
BEGIN
    PERFORM public.gov_login_open(NULL);
    SELECT * INTO v_code FROM public.gov_oauth_codes WHERE code_digest=p_code_digest AND used_at IS NULL;
    IF NOT FOUND THEN
        RETURN NULL;
    END IF;
    RETURN jsonb_build_object('client_id',v_code.client_id,'redirect_uri',v_code.redirect_uri,
        'redirect_uri_explicit',v_code.redirect_uri_explicit,'code_challenge',v_code.code_challenge,
        'resource',v_code.resource,'expires_at',extract(epoch FROM v_code.expires_at),
        'subject',v_code.scope_id::text||'/'||v_code.principal_id::text);
END
$$;

-- Spend an authorization code: a new credential for the person, next to the
-- ones they have (nothing is replaced), valid 90 days.
CREATE FUNCTION gov_oauth_exchange(p_code_digest text, p_client_id text, p_credential_digest text, p_issued_to text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE v_code public.gov_oauth_codes%ROWTYPE; v_link public.gov_login_account_principals%ROWTYPE;
        v_now timestamptz; v_expires timestamptz; v_credential uuid := gen_random_uuid();
        v_issued_to text := left(NULLIF(btrim(COALESCE(p_issued_to,'')),''),200);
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
    v_expires := v_now+interval '90 days';
    INSERT INTO public.gov_credentials(credential_id,scope_id,principal_id,credential_digest,label,access_level,
                                      expires_at,issued_to,purpose)
        VALUES (v_credential,v_code.scope_id,v_code.principal_id,p_credential_digest,'remote-mcp',
                v_link.access_level,v_expires,v_issued_to,'tkos-world 远程 MCP 登录');
    INSERT INTO public.gov_protocol_control_events(scope_id,event_type,detail,actor)
        VALUES (v_code.scope_id,'credential_login_issued',jsonb_build_object('credential_id',v_credential,
            'principal_id',v_code.principal_id,'account_id',v_code.account_id,'client_id',v_code.client_id,
            'issued_to',v_issued_to,'access_level',v_link.access_level,'expires_at',v_expires),'login-oauth');
    PERFORM public.gov_login_open(NULL);
    UPDATE public.gov_oauth_codes SET used_at=v_now, credential_id=v_credential WHERE code_digest=p_code_digest;
    RETURN jsonb_build_object('credential_id',v_credential,'expires_at',extract(epoch FROM v_expires),
        'access_level',v_link.access_level);
END
$$;

CREATE FUNCTION gov_oauth_client(p_client_id text) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
BEGIN
    PERFORM public.gov_login_open(NULL);
    RETURN (SELECT client_info FROM public.gov_oauth_clients WHERE client_id=p_client_id);
END
$$;

-- Dynamic client registration is anonymous: one shared bucket, 10 a minute.
CREATE FUNCTION gov_oauth_register(p_client_id text, p_client_info jsonb, p_requester_digest text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
BEGIN
    PERFORM public.gov_login_open(NULL);
    IF (p_requester_digest ~ '^[0-9a-f]{64}$') IS NOT TRUE OR pg_column_size(p_client_info) > 16384 THEN
        RETURN jsonb_build_object('error','invalid_client_metadata');
    END IF;
    IF public.gov_login_limited(p_requester_digest) THEN
        RETURN jsonb_build_object('error','rate_limited');
    END IF;
    INSERT INTO public.gov_oauth_clients(client_id,client_info) VALUES (p_client_id,p_client_info);
    RETURN jsonb_build_object('client_id',p_client_id);
END
$$;

-- Change the password with the current one; wrong current keys count toward the lock.
CREATE FUNCTION gov_login_change_password(p_email text, p_key text, p_new_salt text, p_new_params text,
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
        WHERE email=lower(btrim(p_email));
    RETURN jsonb_build_object('changed',true);
END
$$;

-- Fixed search_path and no PUBLIC execution (PostgreSQL SECURITY DEFINER
-- guidance). Release grants exactly the nine entry points to the API role.
REVOKE ALL ON FUNCTION gov_login_open(uuid), gov_login_limited(text), gov_login_person_ok(uuid,uuid),
    gov_login_salt(text), gov_login_setup(text,text,text,text,text), gov_login_check(text,text,text,text),
    gov_oauth_authorize(text,uuid,text,text,boolean,text,text,text), gov_oauth_code(text),
    gov_oauth_exchange(text,text,text,text), gov_oauth_client(text), gov_oauth_register(text,jsonb,text),
    gov_login_change_password(text,text,text,text,text,text) FROM PUBLIC;
