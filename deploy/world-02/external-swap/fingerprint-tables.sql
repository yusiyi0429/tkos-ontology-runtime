-- 逐表行数与内容摘要（备份旁证 tables.tsv）。公式与 deploy/remote-production/db_admin.py 的 fingerprint 相同：
-- 每张 public 表取 count(*) 与「各行 md5(to_jsonb(行)::text) 排序拼接后的 md5」，同样排除 runtime_worker_heartbeats。
-- 由 psql -tA -F <TAB> -f 执行，每表一行：表名<TAB>行数<TAB>md5。#77 在恢复出的库上跑同一个文件，按行 diff 即可定位到表。
SELECT format(
  'SELECT %L, count(*), md5(COALESCE(string_agg(row_md5, %L ORDER BY row_md5), %L)) FROM (SELECT md5(to_jsonb(t)::text) AS row_md5 FROM %I.%I AS t) AS rows',
  tablename, '', '', 'public', tablename)
  FROM pg_tables
 WHERE schemaname = 'public' AND tablename <> 'runtime_worker_heartbeats'
 ORDER BY tablename
\gexec
