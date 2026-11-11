-- gov_credentials 逐行（h6 快照 creds-<前缀>.tsv）：凭证 id<TAB>scope<TAB>去掉 last_used_* 的行摘要<TAB>再去掉 revoked_at 的行摘要
-- <TAB>吊销时刻（epoch，未吊销为空）<TAB>签发时刻（epoch）。不出凭证摘要原文，只出 md5。
SELECT s.credential_id, s.scope_id, md5(s.x::text), md5((s.x - 'revoked_at')::text),
       COALESCE(floor(extract(epoch FROM s.revoked_at))::bigint::text, ''), floor(extract(epoch FROM s.created_at))::bigint
  FROM (SELECT t.credential_id, t.scope_id, t.revoked_at, t.created_at,
               (SELECT jsonb_object_agg(e.k, e.v) FROM jsonb_each(to_jsonb(t)) AS e(k, v) WHERE e.k NOT LIKE 'last\_used\_%') AS x
          FROM public.gov_credentials t) s
 ORDER BY s.credential_id;
