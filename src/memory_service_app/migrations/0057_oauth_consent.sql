-- #311: an anonymously registered client may name any https redirect, so a
-- person who logs in through a link someone else built could hand that site
-- an authorization code. A redirect that is not local (a loopback IP literal
-- or localhost) now gets its code only through a separate consent step the
-- person confirms:
--
-- 1. gov_oauth_consent_prepare spends the password ticket (as
--    gov_oauth_authorize does) and records a consent ticket: a row of
--    gov_login_tickets bound to the exact pending request (scope, client,
--    redirect, PKCE challenge, resource, state), single use, 5 minutes.
-- 2. gov_oauth_consent_allow spends the consent ticket and records the code
--    only when every bound value matches; gov_oauth_consent_deny spends it.
-- 3. gov_oauth_authorize keeps local redirects as before and refuses
--    other redirects and consent tickets.
--
-- The database cannot tell a person's click from the API calling both entry
-- points; it guarantees that a non-local code comes from a consent ticket
-- of that same request, after the password, used once. The page, the CSRF
-- cookie and frame-ancestors 'none' make the click the person's.

ALTER TABLE gov_login_tickets ADD COLUMN consent jsonb
    CHECK (consent IS NULL OR jsonb_typeof(consent) = 'object');

-- Same rule as oauth_routes.loopback_redirect on the raw string: http,
-- 127.0.0.1, [::1] or localhost (ASCII letters in any case), an optional
-- port 1-65535 without a leading zero, then / ? or #. Only the consent step
-- treats localhost as local; gov_oauth_redirect_ok still matches it exactly,
-- without the loopback port relaxation. Never NULL.
CREATE FUNCTION gov_oauth_redirect_loopback(p_uri text) RETURNS boolean
LANGUAGE sql IMMUTABLE SET search_path=pg_catalog AS $$
    SELECT COALESCE(p_uri ~ '^http://(127[.]0[.]0[.]1|[[]::1[]]|[Ll][Oo][Cc][Aa][Ll][Hh][Oo][Ss][Tt])(?::(?:6553[0-5]|655[0-2][0-9]|65[0-4][0-9]{2}|6[0-4][0-9]{3}|[1-5][0-9]{4}|[1-9][0-9]{0,3}))?[/?#]', false)
$$;

-- What a consent ticket is bound to; prepare and allow build it the same way.
CREATE FUNCTION gov_oauth_consent_binding(p_scope_id uuid, p_client_id text, p_redirect_uri text,
                                          p_redirect_explicit boolean, p_code_challenge text, p_resource text,
                                          p_state text) RETURNS jsonb
LANGUAGE sql IMMUTABLE SET search_path=pg_catalog AS $$
    SELECT jsonb_build_object('scope_id',p_scope_id,'client_id',p_client_id,'redirect_uri',p_redirect_uri,
        'redirect_explicit',p_redirect_explicit,'code_challenge',p_code_challenge,'resource',p_resource,
        'state',p_state)
$$;

-- 0056's checks and insert after the ticket is spent: a registered client and
-- redirect, a person who may still enter the scope, a 5-minute code.
CREATE FUNCTION gov_oauth_issue_code(p_account_id uuid, p_scope_id uuid, p_client_id text, p_redirect_uri text,
                                     p_redirect_explicit boolean, p_code_challenge text, p_resource text,
                                     p_code_digest text) RETURNS jsonb LANGUAGE plpgsql
SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE v_link public.gov_login_account_principals%ROWTYPE; v_client public.gov_oauth_clients%ROWTYPE;
        v_now timestamptz := clock_timestamp(); v_expires timestamptz := clock_timestamp()+interval '5 minutes';
BEGIN
    SELECT * INTO v_client FROM public.gov_oauth_clients WHERE client_id=p_client_id;
    IF NOT FOUND OR public.gov_oauth_redirect_ok(v_client.client_info->'redirect_uris', p_redirect_uri) IS NOT TRUE THEN
        RETURN jsonb_build_object('error','CLIENT_UNAVAILABLE');
    END IF;
    SELECT * INTO v_link FROM public.gov_login_account_principals
        WHERE account_id=p_account_id AND scope_id=p_scope_id;
    IF NOT FOUND OR NOT public.gov_login_person_ok(v_link.scope_id, v_link.principal_id) THEN
        RETURN jsonb_build_object('error','SCOPE_UNAVAILABLE');
    END IF;
    PERFORM public.gov_login_open(NULL);
    DELETE FROM public.gov_oauth_codes WHERE used_at IS NULL AND expires_at < v_now-interval '1 day';
    INSERT INTO public.gov_oauth_codes(code_digest,client_id,account_id,scope_id,principal_id,redirect_uri,
                                       redirect_uri_explicit,code_challenge,resource,expires_at)
        VALUES (p_code_digest,p_client_id,p_account_id,v_link.scope_id,v_link.principal_id,p_redirect_uri,
                p_redirect_explicit,p_code_challenge,p_resource,v_expires);
    RETURN jsonb_build_object('expires_at',extract(epoch FROM v_expires));
END
$$;

-- 0044's entry point: a password ticket for a local redirect only.
CREATE OR REPLACE FUNCTION gov_oauth_authorize(p_ticket_digest text, p_scope_id uuid, p_client_id text, p_redirect_uri text,
                                    p_redirect_explicit boolean, p_code_challenge text, p_resource text,
                                    p_code_digest text) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE v_ticket public.gov_login_tickets%ROWTYPE; v_now timestamptz := clock_timestamp();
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
    IF v_ticket.consent IS NOT NULL THEN
        RETURN jsonb_build_object('error','LOGIN_EXPIRED');
    END IF;
    IF NOT public.gov_oauth_redirect_loopback(p_redirect_uri) THEN
        RETURN jsonb_build_object('error','CONSENT_REQUIRED');
    END IF;
    RETURN public.gov_oauth_issue_code(v_ticket.account_id, p_scope_id, p_client_id, p_redirect_uri,
                                       p_redirect_explicit, p_code_challenge, p_resource, p_code_digest);
END
$$;

-- Spend a password ticket on one pending request and hand out a consent
-- ticket bound to it, with what the consent page shows: the client's
-- self-reported name and the access level the person has in that scope.
CREATE FUNCTION gov_oauth_consent_prepare(p_ticket_digest text, p_scope_id uuid, p_client_id text, p_redirect_uri text,
                                          p_redirect_explicit boolean, p_code_challenge text, p_resource text,
                                          p_state text, p_consent_digest text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE v_ticket public.gov_login_tickets%ROWTYPE; v_link public.gov_login_account_principals%ROWTYPE;
        v_client public.gov_oauth_clients%ROWTYPE; v_now timestamptz := clock_timestamp();
        v_expires timestamptz := clock_timestamp()+interval '5 minutes';
BEGIN
    PERFORM public.gov_login_open(NULL);
    IF (p_ticket_digest ~ '^[0-9a-f]{64}$' AND p_consent_digest ~ '^[0-9a-f]{64}$') IS NOT TRUE THEN
        RETURN jsonb_build_object('error','LOGIN_EXPIRED');
    END IF;
    SELECT * INTO v_ticket FROM public.gov_login_tickets WHERE ticket_digest=p_ticket_digest FOR UPDATE;
    IF NOT FOUND OR v_ticket.used_at IS NOT NULL OR v_ticket.expires_at <= v_now THEN
        RETURN jsonb_build_object('error','LOGIN_EXPIRED');
    END IF;
    UPDATE public.gov_login_tickets SET used_at=v_now WHERE ticket_digest=p_ticket_digest;
    IF v_ticket.consent IS NOT NULL THEN
        RETURN jsonb_build_object('error','LOGIN_EXPIRED');
    END IF;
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
    INSERT INTO public.gov_login_tickets(ticket_digest,account_id,expires_at,consent)
        VALUES (p_consent_digest,v_ticket.account_id,v_expires,
                public.gov_oauth_consent_binding(p_scope_id,p_client_id,p_redirect_uri,p_redirect_explicit,
                                                 p_code_challenge,p_resource,p_state));
    RETURN jsonb_build_object('client_name',v_client.client_info->>'client_name','access_level',v_link.access_level,
                              'expires_at',extract(epoch FROM v_expires));
END
$$;

-- The person allowed it: spend the consent ticket; record the code only for
-- exactly the request it was bound to. Any use spends it.
CREATE FUNCTION gov_oauth_consent_allow(p_consent_digest text, p_scope_id uuid, p_client_id text, p_redirect_uri text,
                                        p_redirect_explicit boolean, p_code_challenge text, p_resource text,
                                        p_state text, p_code_digest text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE v_ticket public.gov_login_tickets%ROWTYPE; v_now timestamptz := clock_timestamp();
BEGIN
    PERFORM public.gov_login_open(NULL);
    IF (p_consent_digest ~ '^[0-9a-f]{64}$' AND p_code_digest ~ '^[0-9a-f]{64}$') IS NOT TRUE THEN
        RETURN jsonb_build_object('error','LOGIN_EXPIRED');
    END IF;
    SELECT * INTO v_ticket FROM public.gov_login_tickets WHERE ticket_digest=p_consent_digest FOR UPDATE;
    IF NOT FOUND OR v_ticket.used_at IS NOT NULL OR v_ticket.expires_at <= v_now THEN
        RETURN jsonb_build_object('error','LOGIN_EXPIRED');
    END IF;
    UPDATE public.gov_login_tickets SET used_at=v_now WHERE ticket_digest=p_consent_digest;
    IF v_ticket.consent IS DISTINCT FROM public.gov_oauth_consent_binding(p_scope_id,p_client_id,p_redirect_uri,
            p_redirect_explicit,p_code_challenge,p_resource,p_state) THEN
        RETURN jsonb_build_object('error','LOGIN_EXPIRED');
    END IF;
    RETURN public.gov_oauth_issue_code(v_ticket.account_id, p_scope_id, p_client_id, p_redirect_uri,
                                       p_redirect_explicit, p_code_challenge, p_resource, p_code_digest);
END
$$;

-- The person refused: spend the consent ticket, record nothing else.
CREATE FUNCTION gov_oauth_consent_deny(p_consent_digest text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
BEGIN
    PERFORM public.gov_login_open(NULL);
    UPDATE public.gov_login_tickets SET used_at=clock_timestamp()
        WHERE ticket_digest=p_consent_digest AND consent IS NOT NULL AND used_at IS NULL;
    RETURN jsonb_build_object('denied',FOUND);
END
$$;

-- No PUBLIC execution; release grants the three consent entry points to the
-- API role. CREATE OR REPLACE keeps the grants on gov_oauth_authorize.
REVOKE ALL ON FUNCTION gov_oauth_redirect_loopback(text),
    gov_oauth_consent_binding(uuid,text,text,boolean,text,text,text),
    gov_oauth_issue_code(uuid,uuid,text,text,boolean,text,text,text),
    gov_oauth_consent_prepare(text,uuid,text,text,boolean,text,text,text,text),
    gov_oauth_consent_allow(text,uuid,text,text,boolean,text,text,text,text),
    gov_oauth_consent_deny(text) FROM PUBLIC;
