-- 各 scope 的指纹（h1 打基线，h6 快照 scopes-<前缀>.tsv）：scope<TAB>tenant<TAB>对象数<TAB>修订数<TAB>事件数<TAB>回执数
-- <TAB>四张表按 scope 的逐行 md5 合成的摘要（前 16 位）。只读，不出业务内容。
SELECT s.scope_id, s.tenant_id,
       (SELECT count(*) FROM gov_objects o WHERE o.scope_id = s.scope_id),
       (SELECT count(*) FROM gov_object_revisions r WHERE r.scope_id = s.scope_id),
       (SELECT count(*) FROM gov_world_events e WHERE e.scope_id = s.scope_id),
       (SELECT count(*) FROM gov_action_receipts a WHERE a.scope_id = s.scope_id),
       left(md5(concat_ws('|',
         (SELECT md5(COALESCE(string_agg(m, '' ORDER BY m), '')) FROM (SELECT md5(to_jsonb(o)::text) AS m FROM gov_objects o WHERE o.scope_id = s.scope_id) x),
         (SELECT md5(COALESCE(string_agg(m, '' ORDER BY m), '')) FROM (SELECT md5(to_jsonb(r)::text) AS m FROM gov_object_revisions r WHERE r.scope_id = s.scope_id) x),
         (SELECT md5(COALESCE(string_agg(m, '' ORDER BY m), '')) FROM (SELECT md5(to_jsonb(e)::text) AS m FROM gov_world_events e WHERE e.scope_id = s.scope_id) x),
         (SELECT md5(COALESCE(string_agg(m, '' ORDER BY m), '')) FROM (SELECT md5(to_jsonb(a)::text) AS m FROM gov_action_receipts a WHERE a.scope_id = s.scope_id) x))), 16)
  FROM gov_scopes s
 ORDER BY s.created_at, s.scope_id;
