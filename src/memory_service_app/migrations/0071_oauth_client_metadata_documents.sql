-- 0071：Client ID Metadata Documents（CIMD）白名单模式（#42，ADR-0017 2026-12-04 补记）。
--
-- client_id 是 https:// 地址的客户端（CIMD）：API 在 /authorize 时按白名单抓它的元数据文档、核过以后经
-- gov_oauth_cimd_upsert 写进 gov_oauth_clients，因为授权码表的外键与落码时库里的跳转地址复核都要求有这一行。
-- 抓取、SSRF 防护与文档校验都在 API（governed/cimd.py），库只核形状、不外连。动态注册（DCR）的行为不变。
--
--   * 表上记来源（dcr / cimd）、抓取时刻与缓存到期。DCR 的 client_id 不许以 https:// 开头（草案 §9.1，大小写都算），
--     CIMD 的必须以它开头、有抓取时刻和晚于它的到期。现有的行都是 mcp 库生成的 uuid4，默认 dcr，约束直接成立。
--   * gov_oauth_cimd_upsert 写或刷新 CIMD 的行，盖不了 DCR 的行，不占匿名注册的限流桶；gov_oauth_cimd_client 只读
--     CIMD 的行，答文档、到期时刻和按库的时钟是否还新鲜。/token、/revoke 照旧经 gov_oauth_client 读，不看新旧。
--   * 跳转地址复核加三参版本：CIMD 客户端登记的 http://localhost 换任意端口也算（MCP 规范与草案 §4.2 对回环地址的
--     要求），只认原样小写的 localhost，端口之后的部分逐字相同。DCR 客户端照旧走两参版本，localhost 逐字比。
--   * CIMD 客户端落码一律走确认（consent_prepare / consent_allow）：gov_oauth_authorize 的本机直接落码只留给 DCR。
--   * 换令牌时 CIMD 客户端每人每个 client_id 留最近 5 枚：同一个 client_id 是这个人所有装了这家客户端的设备，
--     多出来的吊销最旧的。DCR 客户端照旧吊销这个 client 先前签给他的全部（0056、0068）。

ALTER TABLE gov_oauth_clients
    ADD COLUMN source text NOT NULL DEFAULT 'dcr' CHECK (source IN ('dcr','cimd')),
    ADD COLUMN fetched_at timestamptz,
    ADD COLUMN cache_until timestamptz,
    ADD CONSTRAINT gov_oauth_clients_source_shape CHECK (CASE source
        WHEN 'dcr' THEN lower(left(client_id,8)) <> 'https://' AND fetched_at IS NULL AND cache_until IS NULL
        ELSE left(client_id,8) = 'https://' AND fetched_at IS NOT NULL AND cache_until IS NOT NULL
             AND cache_until > fetched_at END);

-- 0056 的复核，加上 CIMD 客户端的 localhost 放宽：登记与请求都是 http://localhost（只认小写）、可带 1–65535 无前导零的
-- 端口，端口之后以 / ? # 开头的部分逐字相同。和 oauth_routes.loopback_redirect_matches(localhost=True) 同一个式子，
-- tests/test_oauth_loopback_revocation.py 的 CIMD_CASES 按原始字符串同时核两边。p_localhost 不是 true 时就是两参版本。
-- 永远答 true 或 false，不答 NULL。
CREATE FUNCTION gov_oauth_redirect_ok(p_registered jsonb, p_uri text, p_localhost boolean) RETURNS boolean
LANGUAGE sql IMMUTABLE SET search_path=pg_catalog AS $$
    SELECT CASE WHEN public.gov_oauth_redirect_ok(p_registered, p_uri) THEN true
                WHEN p_localhost IS NOT TRUE OR jsonb_typeof(p_registered) IS DISTINCT FROM 'array' OR p_uri IS NULL
                    THEN false
                ELSE EXISTS (
        SELECT 1 FROM jsonb_array_elements_text(p_registered) AS registered(uri)
        WHERE substring(registered.uri FROM '^http://localhost(?::(?:6553[0-5]|655[0-2][0-9]|65[0-4][0-9]{2}|6[0-4][0-9]{3}|[1-5][0-9]{4}|[1-9][0-9]{0,3}))?([/?#].*)$')
              = substring(p_uri FROM '^http://localhost(?::(?:6553[0-5]|655[0-2][0-9]|65[0-4][0-9]{2}|6[0-4][0-9]{3}|[1-5][0-9]{4}|[1-9][0-9]{0,3}))?([/?#].*)$'))
           END
$$;

-- 写或刷新一个 CIMD 客户端：文档是 API 抓来、核过并规范化的那份（只含 client_id、client_name、redirect_uris 与
-- 认证、授权类型）。库只核形状：https:// 开头、不超过 200 字、文档是对象且其中的 client_id 逐字相同、redirect_uris 是
-- 非空数组、不超过 8 KB。缓存秒数夹到 5 分钟到 24 小时。DCR 的行盖不了；不占匿名注册的限流桶。
CREATE FUNCTION gov_oauth_cimd_upsert(p_client_id text, p_client_info jsonb, p_cache_seconds integer)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE v_now timestamptz := clock_timestamp(); v_until timestamptz;
BEGIN
    PERFORM public.gov_login_open(NULL);
    IF (left(p_client_id,8) = 'https://' AND length(p_client_id) <= 200
        AND jsonb_typeof(p_client_info) = 'object' AND p_client_info->>'client_id' = p_client_id
        AND jsonb_typeof(p_client_info->'redirect_uris') = 'array' AND p_client_info->'redirect_uris' <> '[]'::jsonb
        AND pg_column_size(p_client_info) <= 8192) IS NOT TRUE THEN
        RETURN jsonb_build_object('error','invalid_client');
    END IF;
    v_until := v_now + make_interval(secs => LEAST(GREATEST(COALESCE(p_cache_seconds,300),300),86400));
    INSERT INTO public.gov_oauth_clients AS existing(client_id,client_info,source,fetched_at,cache_until)
        VALUES (p_client_id,p_client_info,'cimd',v_now,v_until)
        ON CONFLICT (client_id) DO UPDATE SET client_info=EXCLUDED.client_info, fetched_at=EXCLUDED.fetched_at,
            cache_until=EXCLUDED.cache_until
        WHERE existing.source='cimd';
    IF NOT FOUND THEN
        RETURN jsonb_build_object('error','invalid_client');
    END IF;
    RETURN jsonb_build_object('client_id',p_client_id,'cache_until',extract(epoch FROM v_until));
END
$$;

-- CIMD 客户端库里的那一行：文档、缓存到期（epoch 秒）与按库的时钟是否还没到期；DCR 的行与没有的都答 NULL。
CREATE FUNCTION gov_oauth_cimd_client(p_client_id text) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
BEGIN
    PERFORM public.gov_login_open(NULL);
    RETURN (SELECT jsonb_build_object('client_info',client_info,'cache_until',extract(epoch FROM cache_until),
                                      'fresh',cache_until > clock_timestamp())
            FROM public.gov_oauth_clients WHERE client_id=p_client_id AND source='cimd');
END
$$;

-- 0057 的落码：只把跳转地址复核换成三参版本，CIMD 客户端的 localhost 放宽端口。
CREATE OR REPLACE FUNCTION gov_oauth_issue_code(p_account_id uuid, p_scope_id uuid, p_client_id text, p_redirect_uri text,
                                     p_redirect_explicit boolean, p_code_challenge text, p_resource text,
                                     p_code_digest text) RETURNS jsonb LANGUAGE plpgsql
SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE v_link public.gov_login_account_principals%ROWTYPE; v_client public.gov_oauth_clients%ROWTYPE;
        v_now timestamptz := clock_timestamp(); v_expires timestamptz := clock_timestamp()+interval '5 minutes';
BEGIN
    SELECT * INTO v_client FROM public.gov_oauth_clients WHERE client_id=p_client_id;
    IF NOT FOUND OR public.gov_oauth_redirect_ok(v_client.client_info->'redirect_uris', p_redirect_uri,
                                                 v_client.source = 'cimd') IS NOT TRUE THEN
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

-- 0057 的入口：本机跳转直接落码只留给 DCR 客户端；CIMD 客户端与非本机跳转一样答 CONSENT_REQUIRED，票据照样用掉。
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
    IF NOT public.gov_oauth_redirect_loopback(p_redirect_uri)
       OR EXISTS (SELECT 1 FROM public.gov_oauth_clients WHERE client_id=p_client_id AND source='cimd') THEN
        RETURN jsonb_build_object('error','CONSENT_REQUIRED');
    END IF;
    RETURN public.gov_oauth_issue_code(v_ticket.account_id, p_scope_id, p_client_id, p_redirect_uri,
                                       p_redirect_explicit, p_code_challenge, p_resource, p_code_digest);
END
$$;

-- 0057 的确认第一步：只把跳转地址复核换成三参版本。
CREATE OR REPLACE FUNCTION gov_oauth_consent_prepare(p_ticket_digest text, p_scope_id uuid, p_client_id text, p_redirect_uri text,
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
    IF NOT FOUND OR public.gov_oauth_redirect_ok(v_client.client_info->'redirect_uris', p_redirect_uri,
                                                 v_client.source = 'cimd') IS NOT TRUE THEN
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

-- 0068 的换令牌：只改要吊销哪些。这人经这个 client 领的、还有效的凭证按领取先后从新到旧排
-- （授权码的 used_at，同一时刻再按 credential_id）：DCR 客户端全部吊销，同 0056、0068；CIMD 客户端跳过最新的 4 枚、
-- 吊销其余的，加上这次新签的一枚正好留 5 枚。scope 锁照旧让并发的两次交换先后执行，后一次看得见前一次签的。
CREATE OR REPLACE FUNCTION gov_oauth_exchange(p_code_digest text, p_client_id text, p_credential_digest text,
                                              p_issued_to text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE v_code public.gov_oauth_codes%ROWTYPE; v_link public.gov_login_account_principals%ROWTYPE;
        v_now timestamptz; v_credential uuid := gen_random_uuid();
        v_issued_to text := left(NULLIF(btrim(COALESCE(p_issued_to,'')),''),200);
        v_replaced jsonb; v_epoch bigint; v_kept integer;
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
    SELECT CASE source WHEN 'cimd' THEN 4 ELSE 0 END INTO v_kept
        FROM public.gov_oauth_clients WHERE client_id=v_code.client_id;
    PERFORM public.gov_login_open(v_code.scope_id);
    SELECT COALESCE(jsonb_agg(earlier.credential_id ORDER BY earlier.credential_id),'[]'::jsonb) INTO v_replaced
        FROM (SELECT c.credential_id
              FROM public.gov_credentials c
              JOIN public.gov_oauth_codes o ON o.credential_id=c.credential_id AND o.client_id=v_code.client_id
              WHERE c.scope_id=v_code.scope_id AND c.principal_id=v_code.principal_id AND c.revoked_at IS NULL
                AND (c.expires_at IS NULL OR c.expires_at > v_now)
              ORDER BY o.used_at DESC, c.credential_id DESC
              OFFSET v_kept) AS earlier;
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
                v_link.access_level,NULL,v_issued_to,'world 远程 MCP 登录');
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

-- 不给 PUBLIC 执行；发版给 API 角色授 gov_oauth_cimd_upsert 与 gov_oauth_cimd_client（db_admin.APP_FUNCTIONS）。
-- 三参的复核只由同属主的入口调用。CREATE OR REPLACE 保留另外四个入口原有的授权。
REVOKE ALL ON FUNCTION gov_oauth_redirect_ok(jsonb,text,boolean), gov_oauth_cimd_upsert(text,jsonb,integer),
    gov_oauth_cimd_client(text) FROM PUBLIC;
