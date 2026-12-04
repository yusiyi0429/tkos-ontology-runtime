-- 0072：第一次使用（/oauth/enroll）与结构核心的开通登录（ADR-0022 决定六，2026-12-05 补记）。
--
-- 新同事自己在登录页的「第一次使用」填邮箱、设密码，页面给他一个配对码；他把配对码交给有权的人，有权的人在一次结构
-- 变更里带上邮箱和配对码，提交的事务把这条申请变成账号、连到人主体。邀请码不经对话、不经有权的人。
--
--   * gov_login_enrollments：一次「第一次使用」一行。跨 scope，RLS 同 0044 的登录表（只有登录服务与控制面看得见）。
--     密码同 0044 只存盐、参数与派生键的 SHA-256；配对码只存规范形式的 SHA-256。申请不占用邮箱：同一个邮箱可以有
--     好几条，邮箱有没有账号也不看，页面不当探测器。7 天有效；连上时记下账号与那次结构变更。
--   * gov_login_enroll：页面的入口，匿名。按来源限流（同登录页的桶表，前缀不同）；顺手清掉过期超过 1 天的未用申请、
--     用掉超过 30 天的；未用未过期的全站超过 500 条就不收。
--   * gov_login_enrollment_link：结构核心在一次已记下的结构变更里用。只认本事务记下、本 scope、步骤里正好有这一步
--     open_login 的那次变更（同 0063 栅栏的性质：拦走错路的写入方，不是对抗任意 SQL）。只连本 scope 里启用的、从没有过
--     凭证（含已吊销的）也没连过账号的人；邮箱已有账号（含停用的）就拒绝，永不覆盖（那种情况走控制面 issue-invite）。
--     调用者（控制面事务、以后结构接口的治理事务）之后还要在同一事务里接着写：gov_login_open 改的三个会话变量，返回前
--     （出错返回也一样）设回进来时的值。不用函数的 SET 子句做这件事：PostgreSQL 15 起非超级用户不能在 SET 子句里设
--     app.* 这类占位变量。进来时没设过的变量回来是空串，各谓词对空串与没设过一视同仁。

CREATE TABLE gov_login_enrollments (
    enrollment_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    email text NOT NULL CHECK (email = lower(btrim(email)) AND length(email) BETWEEN 3 AND 254
                               AND email ~ '^[^@[:space:]]+@[^@[:space:]]+$'),
    password_salt text NOT NULL CHECK (password_salt ~ '^[0-9a-f]{32}$'),
    password_params text NOT NULL CHECK (password_params ~ '^scrypt:[0-9]{1,2}:[0-9]{1,2}:[0-9]{1,2}$'),
    password_key_digest text NOT NULL CHECK (password_key_digest ~ '^[0-9a-f]{64}$'),
    pairing_digest text NOT NULL UNIQUE CHECK (pairing_digest ~ '^[0-9a-f]{64}$'),
    requester_digest text NOT NULL CHECK (requester_digest ~ '^[0-9a-f]{64}$'),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    expires_at timestamptz NOT NULL,
    used_at timestamptz,
    account_id uuid REFERENCES gov_login_accounts(account_id),
    change_id uuid REFERENCES gov_structure_changes(change_id),
    CHECK (expires_at > created_at),
    CHECK ((used_at IS NULL) = (account_id IS NULL) AND (used_at IS NULL) = (change_id IS NULL))
);
CREATE INDEX ix_gov_login_enrollments_pending ON gov_login_enrollments (expires_at) WHERE used_at IS NULL;

ALTER TABLE gov_login_enrollments ENABLE ROW LEVEL SECURITY;
ALTER TABLE gov_login_enrollments FORCE ROW LEVEL SECURITY;
CREATE POLICY gov_login_enrollments_login ON gov_login_enrollments
    USING (gov_login_service_on() OR gov_control_plane_on())
    WITH CHECK (gov_login_service_on() OR gov_control_plane_on());

-- 匿名：限流同登录页；7 天有效，答到期时刻（epoch 秒）。配对码摘要撞了答 ENROLL_UNAVAILABLE，API 换一个码再试一次。
CREATE FUNCTION gov_login_enroll(p_email text, p_salt text, p_params text, p_key text, p_pairing_digest text,
                                 p_requester_digest text) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE v_email text := lower(btrim(COALESCE(p_email,''))); v_now timestamptz := clock_timestamp();
        v_expires timestamptz := clock_timestamp()+interval '7 days'; v_inserted integer;
BEGIN
    PERFORM public.gov_login_open(NULL);
    IF (length(v_email) BETWEEN 3 AND 254 AND v_email ~ '^[^@[:space:]]+@[^@[:space:]]+$'
        AND p_salt ~ '^[0-9a-f]{32}$' AND p_params ~ '^scrypt:[0-9]{1,2}:[0-9]{1,2}:[0-9]{1,2}$'
        AND p_key ~ '^[0-9a-f]{64}$' AND p_pairing_digest ~ '^[0-9a-f]{64}$'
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
    INSERT INTO public.gov_login_enrollments(email,password_salt,password_params,password_key_digest,pairing_digest,
                                             requester_digest,created_at,expires_at)
        VALUES (v_email,p_salt,p_params,public.gov_login_key_digest(p_key),p_pairing_digest,p_requester_digest,
                v_now,v_expires)
        ON CONFLICT (pairing_digest) DO NOTHING;
    GET DIAGNOSTICS v_inserted = ROW_COUNT;
    IF v_inserted = 0 THEN
        RETURN jsonb_build_object('error','ENROLL_UNAVAILABLE');
    END IF;
    RETURN jsonb_build_object('expires_at',extract(epoch FROM v_expires));
END
$$;

-- 开通登录那一步写库（内部，只由下面的入口调用）。不论成败只答 jsonb：account_id，或 error（STRUCTURE_CHANGE_REQUIRED、
-- PRINCIPAL_NOT_ELIGIBLE、ENROLLMENT_UNAVAILABLE、EMAIL_HAS_ACCOUNT）。申请不对（没有、邮箱对不上、已用、已过期）不区分，
-- 先于「邮箱已有账号」判：没拿到这个人配对码的人，借它探不出某个邮箱有没有账号。
CREATE FUNCTION gov_login_enrollment_take(p_scope uuid, p_principal uuid, p_email text, p_access_level text,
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
    INSERT INTO public.gov_login_accounts(email,password_salt,password_params,password_key_digest)
        VALUES (v_enrollment.email,v_enrollment.password_salt,v_enrollment.password_params,
                v_enrollment.password_key_digest)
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
    RETURN jsonb_build_object('account_id',v_account);
END
$$;

-- 入口：记下三个会话变量，办完（成败都一样）设回去。
CREATE FUNCTION gov_login_enrollment_link(p_scope uuid, p_principal uuid, p_email text, p_access_level text,
                                          p_pairing_digest text) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE v_login text := current_setting('app.login_service',true);
        v_capability text := current_setting('app.runtime_write_capability',true);
        v_scope text := current_setting('app.governed_scope_id',true);
        v_result jsonb;
BEGIN
    v_result := public.gov_login_enrollment_take(p_scope,p_principal,p_email,p_access_level,p_pairing_digest);
    PERFORM set_config('app.login_service',COALESCE(v_login,''),true),
            set_config('app.runtime_write_capability',COALESCE(v_capability,''),true),
            set_config('app.governed_scope_id',COALESCE(v_scope,''),true);
    RETURN v_result;
END
$$;

-- 不给 PUBLIC 执行；发版给 API 角色授这两个入口（db_admin.APP_FUNCTIONS）：页面用前一个，结构接口上线后它的治理事务用
-- 后一个。控制面以库 owner 身份直接调。gov_login_enrollment_take 只由同属主的入口调用。
REVOKE ALL ON FUNCTION gov_login_enroll(text,text,text,text,text,text),
    gov_login_enrollment_take(uuid,uuid,text,text,text), gov_login_enrollment_link(uuid,uuid,text,text,text) FROM PUBLIC;
