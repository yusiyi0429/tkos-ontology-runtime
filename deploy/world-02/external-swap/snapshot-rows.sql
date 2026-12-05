-- 换版前后的逐行摘要（h6 快照 rows-<前缀>.tsv，供 diffs.py 算每张表增了几行、少了几行）。由 psql -tA -F <TAB> -f 执行，
-- 每行一条：表名<TAB>md5(行的 jsonb 文本)。不含 runtime_worker_heartbeats（同 fingerprint-tables.sql）。两处排除：
--   gov_credentials 去掉 last_used_* 列（每次认证都更新使用采样）；迁移给已有表新加的列也去掉（换前没有这一列、
--   换后是 NULL 或默认值，不去掉的话每行都会变）：gov_login_tickets 的 consent（0057）、gov_scopes 的 company_name（0066）、
--   gov_oauth_clients 的 source、fetched_at、cache_until（0071）、gov_login_accounts 的 email_self_reported（0072）、
--   gov_login_enrollments 的 external_provider、external_issuer、external_subject（0073）。
--   tests/test_world_swap_snapshot_rows.py 核 0057 起每个 ADD COLUMN 都在这里。
SELECT format('SELECT %L, md5((%s)::text) FROM %I.%I AS t', tablename,
              CASE tablename
                WHEN 'gov_credentials'
                  THEN '(SELECT jsonb_object_agg(e.k, e.v) FROM jsonb_each(to_jsonb(t)) AS e(k, v) WHERE e.k NOT LIKE ''last\_used\_%'')'
                WHEN 'gov_login_accounts' THEN 'to_jsonb(t) - ''email_self_reported'''
                WHEN 'gov_login_enrollments' THEN 'to_jsonb(t) - ''external_provider'' - ''external_issuer'' - ''external_subject'''
                WHEN 'gov_login_tickets' THEN 'to_jsonb(t) - ''consent'''
                WHEN 'gov_oauth_clients' THEN 'to_jsonb(t) - ''source'' - ''fetched_at'' - ''cache_until'''
                WHEN 'gov_scopes' THEN 'to_jsonb(t) - ''company_name'''
                ELSE 'to_jsonb(t)'
              END, 'public', tablename)
  FROM pg_tables
 WHERE schemaname = 'public' AND tablename <> 'runtime_worker_heartbeats'
 ORDER BY tablename
\gexec
