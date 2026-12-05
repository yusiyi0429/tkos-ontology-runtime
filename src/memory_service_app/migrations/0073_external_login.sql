-- 0073：远程 MCP 登录页与「第一次使用」接 Google、Microsoft 账号（#50，ADR-0032）。
--
-- 外部身份是和密码平级的另一种凭据，只换「核密码」这一步：之后的选公司、确认页、授权码、凭证照 0044、0056、0057、0066
-- 不变（同 ADR-0023 决定一）。只按提供方给的不变 id 认人：Google 是 (iss, sub)，Microsoft 是 (iss, oid)，iss 里带着
-- 租户 tid。不按邮箱连已有账号。
--
--   * gov_login_external_links：一个外部身份连一个登录账号，一个账号每家最多连一个。飞书的 gov_login_feishu_links 不动。
--   * gov_login_external_states：start 与 callback 之间，同 0065 的 gov_login_feishu_states，多记提供方与来意（登录，
--     或第一次使用）。只存 state 的摘要，10 分钟、一次性。
--   * gov_login_external_holds：callback 核过、还没连上账号的外部身份，10 分钟、一次性，只存口令的摘要。已有账号的人带着它
--     用密码或飞书登录一次就连上（gov_login_external_link）；没有账号的人带着它在「第一次使用」留申请
--     （gov_login_enroll_external）。
--   * gov_login_enrollments：申请也可以存外部身份、不设密码，两者正好有一个。开通登录（gov_login_enrollment_take，签名
--     不变）建没有密码的账号，同一事务写外部身份绑定。
--
-- 库核不了外部身份（client secret 在 API 进程），同 ADR-0023「接受的风险」第一条：库只要求身份出自一次 start 存下、
-- 没用过、没过期的 state。

CREATE TABLE gov_login_external_links (
    provider text NOT NULL CHECK (provider IN ('google','microsoft')),
    issuer text NOT NULL CHECK (length(issuer) BETWEEN 1 AND 255),
    subject text NOT NULL CHECK (length(subject) BETWEEN 1 AND 255),
    account_id uuid NOT NULL REFERENCES gov_login_accounts(account_id),
    linked_via text NOT NULL CHECK (linked_via IN ('login','enrollment','control_plane')),
    linked_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (provider, issuer, subject),
    UNIQUE (account_id, provider)
);

CREATE TABLE gov_login_external_states (
    state_digest text PRIMARY KEY CHECK (state_digest ~ '^[0-9a-f]{64}$'),
    provider text NOT NULL CHECK (provider IN ('google','microsoft')),
    purpose text NOT NULL CHECK (purpose IN ('login','enroll')),
    pending jsonb NOT NULL CHECK (jsonb_typeof(pending) = 'object'),
    expires_at timestamptz NOT NULL,
    used_at timestamptz
);

CREATE TABLE gov_login_external_holds (
    hold_digest text PRIMARY KEY CHECK (hold_digest ~ '^[0-9a-f]{64}$'),
    provider text NOT NULL CHECK (provider IN ('google','microsoft')),
    issuer text NOT NULL CHECK (length(issuer) BETWEEN 1 AND 255),
    subject text NOT NULL CHECK (length(subject) BETWEEN 1 AND 255),
    expires_at timestamptz NOT NULL,
    used_at timestamptz
);

DO $external_rls$
DECLARE target text;
BEGIN
    FOREACH target IN ARRAY ARRAY['gov_login_external_links','gov_login_external_states','gov_login_external_holds']
    LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', target);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', target);
        EXECUTE format('CREATE POLICY %I ON %I USING (gov_login_service_on() OR gov_control_plane_on())'
                       ' WITH CHECK (gov_login_service_on() OR gov_control_plane_on())', target || '_login', target);
    END LOOP;
END
$external_rls$;

-- 登录后连上、开通登录时连上，都记在账号连着的人所在的 scope。控制面的连与解开走控制面自己的写权限。
CREATE POLICY gov_control_events_login_external ON gov_protocol_control_events FOR INSERT
    WITH CHECK (gov_login_service_on() AND gov_scope_matches(scope_id) AND event_type='login_external_linked');

-- 申请：密码那四样（盐、参数、派生键）要么都有、要么都没有；外部身份三样同样；两者正好有一个。0072 的 gov_login_enroll
-- 照旧只写密码那一种。
ALTER TABLE gov_login_enrollments
    ALTER COLUMN password_salt DROP NOT NULL,
    ALTER COLUMN password_params DROP NOT NULL,
    ALTER COLUMN password_key_digest DROP NOT NULL,
    ADD COLUMN external_provider text CHECK (external_provider IN ('google','microsoft')),
    ADD COLUMN external_issuer text CHECK (length(external_issuer) BETWEEN 1 AND 255),
    ADD COLUMN external_subject text CHECK (length(external_subject) BETWEEN 1 AND 255),
    ADD CONSTRAINT ck_gov_login_enrollments_one_credential CHECK (
        (password_salt IS NULL) = (password_key_digest IS NULL)
        AND (password_params IS NULL) = (password_key_digest IS NULL)
        AND (external_issuer IS NULL) = (external_provider IS NULL)
        AND (external_subject IS NULL) = (external_provider IS NULL)
        AND (password_key_digest IS NULL) <> (external_provider IS NULL));

-- 匿名：按来源限流，同登录页的桶表、前缀不同；每次调用顺手删掉过期和用过的 state。
CREATE FUNCTION gov_login_external_start(p_state_digest text, p_provider text, p_purpose text, p_pending jsonb,
                                         p_requester_digest text) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE v_now timestamptz := clock_timestamp();
BEGIN
    PERFORM public.gov_login_open(NULL);
    IF (p_state_digest ~ '^[0-9a-f]{64}$' AND p_requester_digest ~ '^[0-9a-f]{64}$'
        AND p_provider IN ('google','microsoft') AND p_purpose IN ('login','enroll')
        AND jsonb_typeof(p_pending) = 'object' AND pg_column_size(p_pending) <= 16384) IS NOT TRUE THEN
        RETURN jsonb_build_object('error','LOGIN_EXPIRED');
    END IF;
    IF public.gov_login_limited(p_requester_digest) THEN
        RETURN jsonb_build_object('error','LOGIN_RATE_LIMITED');
    END IF;
    DELETE FROM public.gov_login_external_states WHERE expires_at < v_now OR used_at IS NOT NULL;
    INSERT INTO public.gov_login_external_states(state_digest,provider,purpose,pending,expires_at)
        VALUES (p_state_digest,p_provider,p_purpose,p_pending,v_now+interval '10 minutes');
    RETURN jsonb_build_object('expires_at',extract(epoch FROM v_now+interval '10 minutes'));
END
$$;

-- callback 在 API 去问提供方之前：按来源限流，且只有 start 存下、还活着、同一家的 state 才放过去，自己造的 cookie 与
-- state 让服务器替他去换码，做不到。什么都不用掉。
CREATE FUNCTION gov_login_external_open(p_state_digest text, p_provider text, p_requester_digest text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
BEGIN
    PERFORM public.gov_login_open(NULL);
    IF (p_state_digest ~ '^[0-9a-f]{64}$' AND p_requester_digest ~ '^[0-9a-f]{64}$') IS NOT TRUE THEN
        RETURN jsonb_build_object('error','LOGIN_EXPIRED');
    END IF;
    IF public.gov_login_limited(p_requester_digest) THEN
        RETURN jsonb_build_object('error','LOGIN_RATE_LIMITED');
    END IF;
    IF NOT EXISTS (SELECT 1 FROM public.gov_login_external_states WHERE state_digest=p_state_digest
                   AND provider=p_provider AND used_at IS NULL AND expires_at > clock_timestamp()) THEN
        RETURN jsonb_build_object('error','LOGIN_EXPIRED');
    END IF;
    RETURN jsonb_build_object('open',true);
END
$$;

-- callback：API 已用 client secret 换码、按提供方的公钥核过 id_token（库核不了），这里用掉 start 的 state，交回它存的
-- 待办与来意（pending、purpose），外加票据，或出错的原因。p_failure 是提供方拒了或不可用：state 照样用掉。
-- 只按已连的外部身份找账号。没连过的：记一个 10 分钟、一次性的 hold（p_hold_digest），答 EXTERNAL_NOT_LINKED；不看邮箱，
-- 不建账号、不建人。
CREATE FUNCTION gov_login_external(p_state_digest text, p_provider text, p_failure text, p_issuer text, p_subject text,
                                   p_ticket_digest text, p_hold_digest text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE v_state public.gov_login_external_states%ROWTYPE; v_account public.gov_login_accounts%ROWTYPE;
        v_now timestamptz := clock_timestamp(); v_back jsonb;
BEGIN
    PERFORM public.gov_login_open(NULL);
    IF (p_state_digest ~ '^[0-9a-f]{64}$' AND p_ticket_digest ~ '^[0-9a-f]{64}$' AND p_hold_digest ~ '^[0-9a-f]{64}$')
       IS NOT TRUE THEN
        RETURN jsonb_build_object('error','LOGIN_EXPIRED');
    END IF;
    SELECT * INTO v_state FROM public.gov_login_external_states WHERE state_digest=p_state_digest FOR UPDATE;
    IF NOT FOUND OR v_state.provider IS DISTINCT FROM p_provider OR v_state.used_at IS NOT NULL
       OR v_state.expires_at <= v_now THEN
        RETURN jsonb_build_object('error','LOGIN_EXPIRED');
    END IF;
    UPDATE public.gov_login_external_states SET used_at=v_now WHERE state_digest=p_state_digest;
    v_back := jsonb_build_object('pending',v_state.pending,'purpose',v_state.purpose);
    IF p_failure IS NOT NULL THEN
        RETURN jsonb_build_object('error',CASE WHEN p_failure = 'EXTERNAL_REFUSED' THEN p_failure
                                               ELSE 'EXTERNAL_UNAVAILABLE' END) || v_back;
    END IF;
    IF (length(p_issuer) BETWEEN 1 AND 255 AND length(p_subject) BETWEEN 1 AND 255) IS NOT TRUE THEN
        RETURN jsonb_build_object('error','EXTERNAL_UNAVAILABLE') || v_back;
    END IF;
    SELECT a.* INTO v_account FROM public.gov_login_external_links l
        JOIN public.gov_login_accounts a ON a.account_id=l.account_id
        WHERE l.provider=p_provider AND l.issuer=p_issuer AND l.subject=p_subject FOR UPDATE OF a;
    IF NOT FOUND THEN
        DELETE FROM public.gov_login_external_holds WHERE expires_at < v_now OR used_at IS NOT NULL;
        INSERT INTO public.gov_login_external_holds(hold_digest,provider,issuer,subject,expires_at)
            VALUES (p_hold_digest,p_provider,p_issuer,p_subject,v_now+interval '10 minutes');
        RETURN jsonb_build_object('error','EXTERNAL_NOT_LINKED') || v_back;
    END IF;
    IF v_account.disabled_at IS NOT NULL THEN
        RETURN jsonb_build_object('error','ACCOUNT_DISABLED') || v_back;
    END IF;
    RETURN public.gov_login_issue_ticket(v_account.account_id, p_ticket_digest) || v_back;
END
$$;

-- 已有账号的人把 hold 里的外部身份连到自己的账号：要一张刚用密码或飞书登录拿到的、还没用、没过期的票据（不是确认票据），
-- 票据不用掉，登录照常往下走；hold 不论成败都用掉。只连到连着人的账号（审计记在那些 scope）。外部身份已连在别的账号上、
-- 这个账号已连着同一家的另一个身份，都拒绝，不覆盖。同一身份已连在这个账号上答已连上。
CREATE FUNCTION gov_login_external_link(p_hold_digest text, p_provider text, p_ticket_digest text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE v_ticket public.gov_login_tickets%ROWTYPE; v_account public.gov_login_accounts%ROWTYPE;
        v_hold public.gov_login_external_holds%ROWTYPE; v_now timestamptz := clock_timestamp();
        v_holder uuid; v_link record; v_linked integer;
BEGIN
    PERFORM public.gov_login_open(NULL);
    IF (p_hold_digest ~ '^[0-9a-f]{64}$' AND p_ticket_digest ~ '^[0-9a-f]{64}$') IS NOT TRUE THEN
        RETURN jsonb_build_object('error','EXTERNAL_EXPIRED');
    END IF;
    SELECT * INTO v_ticket FROM public.gov_login_tickets WHERE ticket_digest=p_ticket_digest;
    IF NOT FOUND OR v_ticket.used_at IS NOT NULL OR v_ticket.expires_at <= v_now OR v_ticket.consent IS NOT NULL THEN
        RETURN jsonb_build_object('error','LOGIN_EXPIRED');
    END IF;
    SELECT * INTO v_account FROM public.gov_login_accounts WHERE account_id=v_ticket.account_id FOR UPDATE;
    IF v_account.disabled_at IS NOT NULL THEN
        RETURN jsonb_build_object('error','ACCOUNT_DISABLED');
    END IF;
    SELECT * INTO v_hold FROM public.gov_login_external_holds WHERE hold_digest=p_hold_digest FOR UPDATE;
    IF NOT FOUND OR v_hold.provider IS DISTINCT FROM p_provider OR v_hold.used_at IS NOT NULL
       OR v_hold.expires_at <= v_now THEN
        RETURN jsonb_build_object('error','EXTERNAL_EXPIRED');
    END IF;
    UPDATE public.gov_login_external_holds SET used_at=v_now WHERE hold_digest=p_hold_digest;
    SELECT account_id INTO v_holder FROM public.gov_login_external_links
        WHERE provider=v_hold.provider AND issuer=v_hold.issuer AND subject=v_hold.subject;
    IF v_holder = v_account.account_id THEN
        RETURN jsonb_build_object('linked',true);
    ELSIF v_holder IS NOT NULL THEN
        RETURN jsonb_build_object('error','EXTERNAL_LINKED_ELSEWHERE');
    END IF;
    IF EXISTS (SELECT 1 FROM public.gov_login_external_links WHERE account_id=v_account.account_id
               AND provider=v_hold.provider) THEN
        RETURN jsonb_build_object('error','EXTERNAL_PROVIDER_TAKEN');
    END IF;
    IF NOT EXISTS (SELECT 1 FROM public.gov_login_account_principals WHERE account_id=v_account.account_id) THEN
        RETURN jsonb_build_object('error','SCOPE_UNAVAILABLE');
    END IF;
    -- 账号行已锁住，同一账号的另一次连接排在后面；同一身份被别的账号抢先连上时这里不插，照「连在别的账号上」答。
    INSERT INTO public.gov_login_external_links(provider,issuer,subject,account_id,linked_via)
        VALUES (v_hold.provider,v_hold.issuer,v_hold.subject,v_account.account_id,'login') ON CONFLICT DO NOTHING;
    GET DIAGNOSTICS v_linked = ROW_COUNT;
    IF v_linked = 0 THEN
        RETURN jsonb_build_object('error','EXTERNAL_LINKED_ELSEWHERE');
    END IF;
    FOR v_link IN SELECT scope_id, principal_id FROM public.gov_login_account_principals
                  WHERE account_id=v_account.account_id ORDER BY linked_at LOOP
        PERFORM public.gov_login_open(v_link.scope_id);
        INSERT INTO public.gov_protocol_control_events(scope_id,event_type,detail,actor)
            VALUES (v_link.scope_id,'login_external_linked',jsonb_build_object('account_id',v_account.account_id,
                'principal_id',v_link.principal_id,'provider',v_hold.provider,'issuer',v_hold.issuer,
                'subject',v_hold.subject,'linked_via','login'),'login-external');
    END LOOP;
    PERFORM public.gov_login_open(NULL);
    RETURN jsonb_build_object('linked',true);
END
$$;

-- 没有账号的人用 hold 里的外部身份在「第一次使用」留申请：只填邮箱，不设密码。限流、清理与全站 500 条上限同 0072 的
-- gov_login_enroll（同一个限流前缀）；配对码摘要撞了答 PAIRING_TAKEN、hold 不用掉，API 换一个码再试一次；成了 hold 用掉。
-- 不看邮箱有没有账号，也不看这个身份是不是已经连上：都留到开通登录时判。
CREATE FUNCTION gov_login_enroll_external(p_hold_digest text, p_provider text, p_email text, p_pairing_digest text,
                                          p_requester_digest text) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE v_email text := lower(btrim(COALESCE(p_email,''))); v_now timestamptz := clock_timestamp();
        v_expires timestamptz := clock_timestamp()+interval '7 days';
        v_hold public.gov_login_external_holds%ROWTYPE; v_inserted integer;
BEGIN
    PERFORM public.gov_login_open(NULL);
    IF (length(v_email) BETWEEN 3 AND 254 AND v_email ~ '^[^@[:space:]]+@[^@[:space:]]+$'
        AND p_hold_digest ~ '^[0-9a-f]{64}$' AND p_pairing_digest ~ '^[0-9a-f]{64}$'
        AND p_requester_digest ~ '^[0-9a-f]{64}$') IS NOT TRUE THEN
        RETURN jsonb_build_object('error','ENROLL_UNAVAILABLE');
    END IF;
    IF public.gov_login_limited(p_requester_digest) THEN
        RETURN jsonb_build_object('error','LOGIN_RATE_LIMITED');
    END IF;
    DELETE FROM public.gov_login_enrollments
        WHERE (used_at IS NULL AND expires_at < v_now-interval '1 day') OR used_at < v_now-interval '30 days';
    IF (SELECT count(*) FROM public.gov_login_enrollments WHERE used_at IS NULL AND expires_at > v_now) >= 500 THEN
        RETURN jsonb_build_object('error','ENROLL_UNAVAILABLE');
    END IF;
    SELECT * INTO v_hold FROM public.gov_login_external_holds WHERE hold_digest=p_hold_digest FOR UPDATE;
    IF NOT FOUND OR v_hold.provider IS DISTINCT FROM p_provider OR v_hold.used_at IS NOT NULL
       OR v_hold.expires_at <= v_now THEN
        RETURN jsonb_build_object('error','EXTERNAL_EXPIRED');
    END IF;
    INSERT INTO public.gov_login_enrollments(email,external_provider,external_issuer,external_subject,pairing_digest,
                                             requester_digest,created_at,expires_at)
        VALUES (v_email,v_hold.provider,v_hold.issuer,v_hold.subject,p_pairing_digest,p_requester_digest,v_now,v_expires)
        ON CONFLICT (pairing_digest) DO NOTHING;
    GET DIAGNOSTICS v_inserted = ROW_COUNT;
    IF v_inserted = 0 THEN
        RETURN jsonb_build_object('error','PAIRING_TAKEN');
    END IF;
    UPDATE public.gov_login_external_holds SET used_at=v_now WHERE hold_digest=p_hold_digest;
    RETURN jsonb_build_object('expires_at',extract(epoch FROM v_expires));
END
$$;

-- 0072 的开通登录，原样照抄，只改两处：账号的密码那几列取自申请（外部身份的申请没有密码，password_set_at 也空着）；
-- 申请存的是外部身份时，先看它有没有连在别的账号上（EXTERNAL_IDENTITY_LINKED，在申请对不对之后判），建好账号后同一
-- 事务写绑定（linked_via enrollment）并记审计。CREATE OR REPLACE 保留属主与 0072 的 REVOKE。
CREATE OR REPLACE FUNCTION gov_login_enrollment_take(p_scope uuid, p_principal uuid, p_email text, p_access_level text,
                                          p_pairing_digest text) RETURNS jsonb LANGUAGE plpgsql
SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE v_declared text := NULLIF(current_setting('app.structure_change_id',true),'');
        v_change uuid; v_principal public.gov_principals%ROWTYPE;
        v_enrollment public.gov_login_enrollments%ROWTYPE; v_account uuid;
BEGIN
    PERFORM public.gov_login_open(p_scope);
    IF v_declared ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' THEN
        SELECT change_id INTO v_change FROM public.gov_structure_changes
         WHERE change_id=v_declared::uuid AND scope_id=p_scope AND txid=txid_current()
           AND steps @> jsonb_build_array(jsonb_build_object('step','open_login','principal_id',p_principal,
                                                             'email',p_email,'access_level',p_access_level,
                                                             'pairing_code_sha256',p_pairing_digest));
    END IF;
    IF v_change IS NULL THEN
        RETURN jsonb_build_object('error','STRUCTURE_CHANGE_REQUIRED');
    END IF;
    SELECT * INTO v_principal FROM public.gov_principals WHERE scope_id=p_scope AND principal_id=p_principal;
    IF NOT FOUND OR v_principal.principal_type <> 'human' OR NOT v_principal.active
       OR EXISTS (SELECT 1 FROM public.gov_credentials WHERE scope_id=p_scope AND principal_id=p_principal)
       OR EXISTS (SELECT 1 FROM public.gov_login_account_principals WHERE scope_id=p_scope AND principal_id=p_principal)
    THEN
        RETURN jsonb_build_object('error','PRINCIPAL_NOT_ELIGIBLE');
    END IF;
    SELECT * INTO v_enrollment FROM public.gov_login_enrollments WHERE pairing_digest=p_pairing_digest FOR UPDATE;
    IF NOT FOUND OR v_enrollment.email IS DISTINCT FROM p_email OR v_enrollment.used_at IS NOT NULL
       OR v_enrollment.expires_at <= clock_timestamp() THEN
        RETURN jsonb_build_object('error','ENROLLMENT_UNAVAILABLE');
    END IF;
    IF v_enrollment.external_provider IS NOT NULL AND EXISTS (
        SELECT 1 FROM public.gov_login_external_links WHERE provider=v_enrollment.external_provider
           AND issuer=v_enrollment.external_issuer AND subject=v_enrollment.external_subject) THEN
        RETURN jsonb_build_object('error','EXTERNAL_IDENTITY_LINKED');
    END IF;
    INSERT INTO public.gov_login_accounts(email,password_salt,password_params,password_key_digest,password_set_at,
                                          email_self_reported)
        VALUES (v_enrollment.email,v_enrollment.password_salt,v_enrollment.password_params,
                v_enrollment.password_key_digest,
                CASE WHEN v_enrollment.password_key_digest IS NOT NULL THEN clock_timestamp() END,true)
        ON CONFLICT (email) DO NOTHING RETURNING account_id INTO v_account;
    IF v_account IS NULL THEN
        RETURN jsonb_build_object('error','EMAIL_HAS_ACCOUNT');
    END IF;
    INSERT INTO public.gov_login_account_principals(scope_id,principal_id,account_id,access_level)
        VALUES (p_scope,p_principal,v_account,p_access_level);
    UPDATE public.gov_login_enrollments SET used_at=clock_timestamp(), account_id=v_account, change_id=v_change
        WHERE enrollment_id=v_enrollment.enrollment_id;
    INSERT INTO public.gov_protocol_control_events(scope_id,event_type,detail,actor)
        VALUES (p_scope,'login_account_set',jsonb_build_object('enrollment_id',v_enrollment.enrollment_id,
            'account_id',v_account,'principal_id',p_principal,'access_level',p_access_level,'change_id',v_change),
            'structure-enroll');
    IF v_enrollment.external_provider IS NOT NULL THEN
        -- 上面刚判过没连；并发里被别处抢先连上就撞主键，整个结构变更失败，什么都不留。
        INSERT INTO public.gov_login_external_links(provider,issuer,subject,account_id,linked_via)
            VALUES (v_enrollment.external_provider,v_enrollment.external_issuer,v_enrollment.external_subject,v_account,
                    'enrollment');
        INSERT INTO public.gov_protocol_control_events(scope_id,event_type,detail,actor)
            VALUES (p_scope,'login_external_linked',jsonb_build_object('account_id',v_account,'principal_id',p_principal,
                'provider',v_enrollment.external_provider,'issuer',v_enrollment.external_issuer,
                'subject',v_enrollment.external_subject,'linked_via','enrollment','change_id',v_change),
                'structure-enroll');
    END IF;
    RETURN jsonb_build_object('account_id',v_account);
END
$$;

-- 不给 PUBLIC 执行；发版给 API 角色授这五个入口（db_admin.APP_FUNCTIONS）。控制面以库 owner 身份直接写表。
REVOKE ALL ON FUNCTION gov_login_external_start(text,text,text,jsonb,text), gov_login_external_open(text,text,text),
    gov_login_external(text,text,text,text,text,text,text), gov_login_external_link(text,text,text),
    gov_login_enroll_external(text,text,text,text,text) FROM PUBLIC;
