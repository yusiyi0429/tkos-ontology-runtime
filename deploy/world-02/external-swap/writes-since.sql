-- 某时刻之后库里记下的写入（h7 用来解释快照与读取的差异）。psql -v t=<epoch> -tA -F <TAB> -f 执行，每行：
-- 种类<TAB>scope<TAB>对象或凭证 id<TAB>动作类型/版本/事件种类/吊销或签发<TAB>记录时刻（epoch）<TAB>用来匹配对象 id 的引用文本。
-- 只取 id、类型、版本、时刻与引用；不取回执的 result、修订的 payload、事件的 content。
SELECT 'receipt', scope_id, COALESCE(target_object_id::text, ''), action_type,
       floor(extract(epoch FROM recorded_at))::bigint, object_versions::text
  FROM gov_action_receipts WHERE recorded_at >= to_timestamp(:t)
UNION ALL
SELECT 'revision', scope_id, object_id::text, 'v' || object_version, floor(extract(epoch FROM recorded_at))::bigint, ''
  FROM gov_object_revisions WHERE recorded_at >= to_timestamp(:t)
UNION ALL
SELECT 'event', scope_id, '', kind, floor(extract(epoch FROM recorded_at))::bigint, subject_refs::text
  FROM gov_world_events WHERE recorded_at >= to_timestamp(:t)
UNION ALL
SELECT 'credential', scope_id, credential_id::text,
       CASE WHEN revoked_at >= to_timestamp(:t) THEN 'revoked' ELSE 'created' END,
       floor(extract(epoch FROM GREATEST(created_at, COALESCE(revoked_at, created_at))))::bigint, ''
  FROM gov_credentials WHERE created_at >= to_timestamp(:t) OR revoked_at >= to_timestamp(:t)
ORDER BY 5, 1;
