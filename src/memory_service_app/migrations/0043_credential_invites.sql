-- #232: one-time, 24-hour invitations for existing human principals.
-- The API stays on its application role. Only the constrained SECURITY DEFINER
-- entry point can consume an invite, replace credentials and append its audit.
CREATE TABLE gov_credential_invites (
    invite_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    scope_id uuid NOT NULL REFERENCES gov_scopes(scope_id),
    principal_id uuid NOT NULL,
    invite_digest text NOT NULL UNIQUE CHECK (invite_digest ~ '^[0-9a-f]{64}$'),
    access_level text NOT NULL CHECK (access_level IN ('full','read')),
    credential_expires_in_days integer CHECK (credential_expires_in_days >= 1),
    label text NOT NULL DEFAULT '',
    issued_to text CHECK (issued_to=btrim(issued_to) AND length(issued_to) BETWEEN 1 AND 200),
    purpose text CHECK (purpose=btrim(purpose) AND length(purpose) BETWEEN 1 AND 500),
    grace_minutes integer NOT NULL DEFAULT 5 CHECK (grace_minutes >= 0),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    expires_at timestamptz NOT NULL DEFAULT clock_timestamp()+interval '24 hours',
    claimed_at timestamptz,
    credential_id uuid REFERENCES gov_credentials(credential_id),
    FOREIGN KEY(scope_id,principal_id) REFERENCES gov_principals(scope_id,principal_id),
    CHECK ((claimed_at IS NULL) = (credential_id IS NULL))
);
CREATE INDEX ix_gov_invites_principal ON gov_credential_invites(scope_id,principal_id);

-- Ephemeral global rate buckets, outside business scope fingerprints. No IPs,
-- codes or credentials are stored here; entries older than an hour are removed.
CREATE TABLE runtime_credential_claim_limits (
    requester_digest text PRIMARY KEY CHECK (requester_digest ~ '^[0-9a-f]{64}$'),
    window_started_at timestamptz NOT NULL,
    attempts integer NOT NULL CHECK (attempts BETWEEN 1 AND 11)
);
CREATE INDEX ix_runtime_claim_window ON runtime_credential_claim_limits(window_started_at);

CREATE FUNCTION gov_credential_claim_on() RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT current_setting('app.credential_claim',true) IS NOT DISTINCT FROM 'on'
       AND current_user = (SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname=current_database())
$$;

ALTER TABLE gov_credential_invites ENABLE ROW LEVEL SECURITY;
ALTER TABLE gov_credential_invites FORCE ROW LEVEL SECURITY;
CREATE POLICY gov_invites_control ON gov_credential_invites
    USING (gov_control_plane_on() OR gov_credential_claim_on())
    WITH CHECK (gov_control_plane_on() OR gov_credential_claim_on());
ALTER TABLE runtime_credential_claim_limits ENABLE ROW LEVEL SECURITY;
ALTER TABLE runtime_credential_claim_limits FORCE ROW LEVEL SECURITY;
CREATE POLICY runtime_claim_limits_control ON runtime_credential_claim_limits
    USING (gov_control_plane_on() OR gov_credential_claim_on())
    WITH CHECK (gov_control_plane_on() OR gov_credential_claim_on());

-- GUCs alone never open these policies: claim mode additionally requires the
-- database owner as CURRENT_USER, which the application cannot impersonate.
CREATE POLICY gov_credentials_invite_claim ON gov_credentials
    USING (gov_credential_claim_on() AND gov_scope_matches(scope_id))
    WITH CHECK (gov_credential_claim_on() AND gov_scope_matches(scope_id));
CREATE POLICY gov_control_events_invite_claim ON gov_protocol_control_events FOR INSERT
    WITH CHECK (gov_credential_claim_on() AND gov_scope_matches(scope_id) AND event_type='credential_claimed');

CREATE FUNCTION gov_claim_credential(p_invite_digest text, p_credential_digest text, p_requester_digest text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp
AS $$
DECLARE
    invitation public.gov_credential_invites%ROWTYPE;
    v_attempts integer;
    v_now timestamptz := clock_timestamp();
    v_claimed timestamptz;
    v_expires timestamptz;
    v_credential uuid := gen_random_uuid();
    v_epoch bigint;
    v_replaced jsonb;
BEGIN
    PERFORM set_config('app.credential_claim','on',true);
    PERFORM set_config('app.runtime_write_capability','world-runtime-a1',true);
    IF (p_invite_digest ~ '^[0-9a-f]{64}$' AND p_credential_digest ~ '^[0-9a-f]{64}$'
        AND p_requester_digest ~ '^[0-9a-f]{64}$') IS NOT TRUE THEN
        RETURN jsonb_build_object('error','INVITE_UNAVAILABLE');
    END IF;
    DELETE FROM public.runtime_credential_claim_limits WHERE window_started_at < v_now-interval '1 hour';
    INSERT INTO public.runtime_credential_claim_limits AS bucket VALUES (p_requester_digest,v_now,1)
    ON CONFLICT(requester_digest) DO UPDATE SET
        attempts=CASE WHEN bucket.window_started_at <= v_now-interval '1 minute' THEN 1
                      ELSE LEAST(bucket.attempts+1,11) END,
        window_started_at=CASE WHEN bucket.window_started_at <= v_now-interval '1 minute' THEN v_now
                               ELSE bucket.window_started_at END
    RETURNING attempts INTO v_attempts;
    IF v_attempts > 10 THEN
        RETURN jsonb_build_object('error','INVITE_RATE_LIMITED');
    END IF;

    SELECT * INTO invitation FROM public.gov_credential_invites WHERE invite_digest=p_invite_digest;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('error','INVITE_UNAVAILABLE');
    END IF;
    PERFORM set_config('app.governed_scope_id',invitation.scope_id::text,true);
    -- Same fence and lock order as credential issue/rotation/revocation. Re-read
    -- the invitation after waiting, so concurrent or expired claims cannot win.
    PERFORM 1 FROM public.gov_scopes WHERE scope_id=invitation.scope_id FOR UPDATE;
    SELECT * INTO invitation FROM public.gov_credential_invites WHERE invite_digest=p_invite_digest FOR UPDATE;
    v_claimed := clock_timestamp();
    IF invitation.claimed_at IS NOT NULL OR invitation.expires_at <= v_claimed
       OR NOT EXISTS (SELECT 1 FROM public.gov_principals WHERE scope_id=invitation.scope_id
                       AND principal_id=invitation.principal_id AND active AND principal_type='human')
       OR NOT EXISTS (SELECT 1 FROM public.gov_role_assignments WHERE scope_id=invitation.scope_id
                       AND principal_id=invitation.principal_id AND active AND valid_from <= v_claimed
                       AND (valid_to IS NULL OR valid_to > v_claimed)) THEN
        RETURN jsonb_build_object('error','INVITE_UNAVAILABLE');
    END IF;
    UPDATE public.gov_scopes SET auth_epoch=auth_epoch+1 WHERE scope_id=invitation.scope_id RETURNING auth_epoch INTO v_epoch;
    SELECT COALESCE(jsonb_agg(credential_id ORDER BY credential_id),'[]'::jsonb) INTO v_replaced
        FROM public.gov_credentials WHERE scope_id=invitation.scope_id AND principal_id=invitation.principal_id
        AND revoked_at IS NULL AND (expires_at IS NULL OR expires_at > v_claimed);
    IF invitation.grace_minutes=0 THEN
        UPDATE public.gov_credentials SET revoked_at=v_claimed
            WHERE scope_id=invitation.scope_id AND principal_id=invitation.principal_id AND revoked_at IS NULL;
    ELSE
        UPDATE public.gov_credentials SET expires_at=LEAST(COALESCE(expires_at,'infinity'::timestamptz),
                                                          v_claimed+make_interval(mins=>invitation.grace_minutes))
            WHERE scope_id=invitation.scope_id AND principal_id=invitation.principal_id AND revoked_at IS NULL;
    END IF;
    v_expires := CASE WHEN invitation.credential_expires_in_days IS NULL THEN NULL
                     ELSE v_claimed+make_interval(days=>invitation.credential_expires_in_days) END;
    INSERT INTO public.gov_credentials(credential_id,scope_id,principal_id,credential_digest,label,access_level,
                                      expires_at,issued_to,purpose)
        VALUES(v_credential,invitation.scope_id,invitation.principal_id,p_credential_digest,invitation.label,
               invitation.access_level,v_expires,invitation.issued_to,invitation.purpose);
    UPDATE public.gov_credential_invites SET claimed_at=v_claimed,credential_id=v_credential WHERE invite_id=invitation.invite_id;
    INSERT INTO public.gov_protocol_control_events(scope_id,event_type,detail,actor)
        VALUES(invitation.scope_id,'credential_claimed',jsonb_build_object(
            'invite_id',invitation.invite_id,'credential_id',v_credential,'principal_id',invitation.principal_id,
            'access_level',invitation.access_level,'expires_at',v_expires,'issued_to',invitation.issued_to,
            'purpose',invitation.purpose,'grace_minutes',invitation.grace_minutes,
            'replaced_credential_ids',v_replaced,'auth_epoch',v_epoch),'credential-claim');
    RETURN jsonb_build_object('invite_id',invitation.invite_id,'credential_id',v_credential,
        'scope_id',invitation.scope_id,'principal_id',invitation.principal_id,
        'access_level',invitation.access_level,'expires_at',v_expires);
END
$$;
-- Fixed trusted search_path and no default PUBLIC execution, per PostgreSQL's
-- SECURITY DEFINER guidance. Release grants only this signature to the API role.
REVOKE ALL ON FUNCTION gov_claim_credential(text,text,text) FROM PUBLIC;
