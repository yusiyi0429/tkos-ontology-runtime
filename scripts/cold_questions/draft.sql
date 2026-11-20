-- 冷问题候选的取数（只读）。用法见 scripts/cold_questions/README.md。
--
-- 每行一个 JSON，t 标明是哪类事实。和规则分的 extract.sql 不同，这里取正文与对象标题：本人要对着它们挑题、改措辞。
-- 所以输出只能落在本机 700 的目录里（README 的命令先 umask 077），不进会话、不进仓库。主体只带「是否测试身份」，
-- 不取显示名：题目不按人出。
--
-- 变量：scope（生产 scope 的 scope_id）、since、until（起草哪一段的写入，带时区，左闭右开）。
\set ON_ERROR_STOP on
\if :{?scope}
\else
DO $$BEGIN RAISE EXCEPTION '缺 -v scope=<生产 scope 的 scope_id>'; END$$;
\endif
\if :{?since}
\else
DO $$BEGIN RAISE EXCEPTION '缺 -v since=<起草的起点，带时区>'; END$$;
\endif
\if :{?until}
\else
DO $$BEGIN RAISE EXCEPTION '缺 -v until=<起草的终点，带时区，不含>'; END$$;
\endif
\pset footer off
\t on
\a
BEGIN READ ONLY;
SET LOCAL statement_timeout = '60s';

-- 库里没有这个 scope 时取不到，后面引用未设的变量报错退出
SELECT scope_id AS prod_scope FROM gov_scopes WHERE scope_id = :'scope' \gset

SELECT json_build_object('t', 'extracted', 'at', clock_timestamp(), 'since', :'since'::timestamptz,
                         'until', :'until'::timestamptz);

-- 全部对象的最新修订：类型、版本、标题、顶层引用字段（主干上一级从这里按登记的 spine_parent_field 取），
-- 快照另带主体与 as_of
SELECT json_build_object('t', 'object', 'object_id', o.object_id, 'object_type', o.object_type,
                         'version', r.object_version, 'title', r.payload->>'title',
                         'subject_id', r.payload->'subject_ref'->>'object_id', 'as_of', r.payload->>'as_of',
                         'refs', (SELECT COALESCE(jsonb_object_agg(f.key, f.value->>'object_id'), '{}'::jsonb)
                                    FROM jsonb_each(CASE WHEN jsonb_typeof(r.payload) = 'object'
                                                         THEN r.payload ELSE '{}' END) f
                                   WHERE jsonb_typeof(f.value) = 'object' AND f.value ? 'object_id'))
  FROM gov_objects o
  JOIN LATERAL (SELECT x.object_version, x.payload FROM gov_object_revisions x
                 WHERE x.scope_id = o.scope_id AND x.object_id = o.object_id
                 ORDER BY x.object_version DESC LIMIT 1) r ON true
 WHERE o.scope_id = :'prod_scope';

-- 事件：这一段里记的全部事件，加上它们引用（content.refs）或更正、撤回（supersedes_event_id）的事件（可以更早）。
-- 正文只取 content.text 的前 2000 字。
SELECT json_build_object('t', 'event', 'event_id', e.event_id, 'kind', e.kind, 'category', e.category, 'outcome', e.outcome,
                         'occurred_at', e.occurred_at, 'recorded_at', e.recorded_at,
                         'subject_id', e.subject_refs->0->>'object_id', 'supersedes_event_id', e.supersedes_event_id,
                         'cites', (SELECT COALESCE(json_agg(ref->>'event_id'), '[]'::json)
                                     FROM jsonb_array_elements(CASE WHEN jsonb_typeof(e.content->'refs') = 'array'
                                                                    THEN e.content->'refs' ELSE '[]' END) ref
                                    WHERE jsonb_typeof(ref) = 'object' AND ref ? 'event_id'),
                         'in_window', e.recorded_at >= :'since'::timestamptz AND e.recorded_at < :'until'::timestamptz,
                         'test', COALESCE(p.display_name LIKE '%测试%', false),
                         'text', left(e.content->>'text', 2000))
  FROM gov_world_events e
  LEFT JOIN gov_principals p ON p.scope_id = e.scope_id AND p.principal_id = e.principal_id
 WHERE e.scope_id = :'prod_scope'
   AND ((e.recorded_at >= :'since'::timestamptz AND e.recorded_at < :'until'::timestamptz)
        OR e.event_id::text IN (
            SELECT w.supersedes_event_id::text FROM gov_world_events w
             WHERE w.scope_id = :'prod_scope' AND w.supersedes_event_id IS NOT NULL
               AND w.recorded_at >= :'since'::timestamptz AND w.recorded_at < :'until'::timestamptz
            UNION
            SELECT ref->>'event_id' FROM gov_world_events w
             CROSS JOIN LATERAL jsonb_array_elements(CASE WHEN jsonb_typeof(w.content->'refs') = 'array'
                                                          THEN w.content->'refs' ELSE '[]' END) ref
             WHERE w.scope_id = :'prod_scope' AND jsonb_typeof(ref) = 'object' AND ref ? 'event_id'
               AND w.recorded_at >= :'since'::timestamptz AND w.recorded_at < :'until'::timestamptz));

-- 每个对象（事件的第一个主体，同生命周期的推导）任何时刻记过的事件种类，不分窗口、不分谁记的：「没定过」的题要知道
-- 一道门从没记过。只一行，没有事件时是空对象；draft.py 见不到这一行就报错（旧的 draft.sql 取的事实）。
SELECT json_build_object('t', 'kinds_seen', 'by_subject', COALESCE(json_object_agg(s.subject_id, s.kinds), '{}'::json))
  FROM (SELECT e.subject_refs->0->>'object_id' AS subject_id, json_agg(DISTINCT e.kind ORDER BY e.kind) AS kinds
          FROM gov_world_events e
         WHERE e.scope_id = :'prod_scope' AND e.subject_refs->0->>'object_id' IS NOT NULL
         GROUP BY 1) s;

-- 这一段里写的状态快照修订：只为知道哪些主体这一段有人写过
SELECT json_build_object('t', 'snapshot_write', 'object_id', r.object_id, 'object_version', r.object_version,
                         'subject_id', r.payload->'subject_ref'->>'object_id', 'recorded_at', r.valid_from,
                         'test', COALESCE(p.display_name LIKE '%测试%', false))
  FROM gov_object_revisions r
  JOIN gov_objects o ON o.scope_id = r.scope_id AND o.object_id = r.object_id
  LEFT JOIN gov_principals p ON p.scope_id = r.scope_id AND p.principal_id = r.recorded_by
 WHERE r.scope_id = :'prod_scope' AND o.object_type = 'StateSnapshot'
   AND r.valid_from >= :'since'::timestamptz AND r.valid_from < :'until'::timestamptz;

ROLLBACK;
