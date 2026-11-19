-- world 写入规则分的取数（只读）。用法见 scripts/rule_scores/README.md。
--
-- 每行一个 JSON，t 标明是哪类事实。只取 id、类型、时刻与计数，不取事件正文、快照正文与显示名
-- （主体只带「是否测试身份」一项）。母体口径同第一轮取样（artifacts/langfuse-eval-round1-20261113/sample.sql）：
-- 生产 scope，外部事件按 recorded_at、快照修订按 valid_from 不早于 since，去掉显示名含「测试」的主体。
--
-- 变量：scope（生产 scope 的 scope_id；tenant_id 可改名，不当键，A27）。
-- since 不再由命令行给：取数时刻减 30 天（同 rule_scores.RETENTION）。Langfuse 生产 trace 满 30 天删，
-- 更老的写入打了分，publish.py 会在 rule-scores-backfill 里把删掉的 trace 补建回来。
-- 起算日不早于 2026-10-31 16:00Z（新加坡 11/01 0 点，同 rule_scores.SINCE_FLOOR）：第一轮人标取样的母体只取 11 月，
-- 第二轮标注抽样（E2）与健康基线（E1）也按这个口径。2026-11-30 16:00Z 以后减 30 天就晚于它，自然不起作用，留着无害。
\set ON_ERROR_STOP on
\if :{?scope}
\else
DO $$BEGIN RAISE EXCEPTION '缺 -v scope=<生产 scope 的 scope_id>（A27 起不再按 -v tenant 取）'; END$$;
\endif
\if :{?since}
DO $$BEGIN RAISE EXCEPTION '不再收 -v since：起算日由取数时刻减 30 天、不早于 2026-10-31 16:00Z（11/19 起），去掉 run.sh 里的 -v since'; END$$;
\endif
\pset footer off
\t on
\a
BEGIN READ ONLY;
SET LOCAL statement_timeout = '60s';

-- 只读事务里不能建临时视图：scope 用 \gset 取进变量；库里没有这个 scope 时取不到，后面引用未设的变量报错退出
SELECT scope_id AS prod_scope FROM gov_scopes WHERE scope_id = :'scope' \gset

-- 取数时刻：判「满 7 天」不能晚于它（之后的读与引用不在这份事实里）。起算日 since 由同一个时刻减 30 天：
-- 按 UTC 减，正好 30×24 小时，同 Python 的 timedelta（会话时区有夏令时也不差一小时）。
-- 再取它与下限 2026-10-31 16:00Z（新加坡 11/01 0 点，同 rule_scores.SINCE_FLOOR）里晚的那个，理由见文件头。
SELECT n.at AS extracted_at,
       GREATEST((n.at AT TIME ZONE 'UTC' - interval '30 days') AT TIME ZONE 'UTC', timestamptz '2026-10-31 16:00:00+00')
         AS since
  FROM (SELECT clock_timestamp() AS at) n \gset
SELECT json_build_object('t', 'extracted', 'at', :'extracted_at'::timestamptz, 'since', :'since'::timestamptz);

-- 主体：只带类型与是否测试身份
SELECT json_build_object('t', 'principal', 'principal_id', p.principal_id, 'principal_type', p.principal_type,
                         'test', p.display_name LIKE '%测试%')
  FROM gov_principals p WHERE p.scope_id = :'prod_scope';

-- 域（责任单元落在域上；只带 id 与名字，名字是单元名不是人名）
SELECT json_build_object('t', 'domain', 'domain_id', d.domain_id, 'name', d.name)
  FROM gov_domains d WHERE d.scope_id = :'prod_scope';

-- 角色指派，带撤销时刻（迁移 0063 起有名册历史；之前撤的没有时刻，revoked_at 为空且 active 为假）
SELECT json_build_object('t', 'assignment', 'assignment_id', a.assignment_id, 'principal_id', a.principal_id,
                         'domain_id', a.domain_id, 'role', a.role, 'active', a.active,
                         'valid_from', a.valid_from, 'valid_to', a.valid_to,
                         'revoked_at', (SELECT min(h.recorded_at) FROM gov_roster_history h
                                         WHERE h.scope_id = a.scope_id AND h.table_name = 'gov_role_assignments'
                                           AND h.row_id = a.assignment_id AND h.op = 'UPDATE'
                                           AND (h.old_row->>'active')::boolean AND NOT (h.new_row->>'active')::boolean))
  FROM gov_role_assignments a WHERE a.scope_id = :'prod_scope';

-- 全部对象的类型与所在域
SELECT json_build_object('t', 'object', 'object_id', o.object_id, 'object_type', o.object_type, 'domain_id', o.domain_id)
  FROM gov_objects o WHERE o.scope_id = :'prod_scope';

-- 业务对象每个修订的责任人属性（判 DRI、被指派人用写入当时生效的那一版）
SELECT json_build_object('t', 'revision', 'object_id', r.object_id, 'object_version', r.object_version,
                         'valid_from', r.valid_from, 'responsible', r.payload->>'responsible')
  FROM gov_object_revisions r JOIN gov_objects o ON o.scope_id = r.scope_id AND o.object_id = r.object_id
 WHERE r.scope_id = :'prod_scope' AND o.object_type <> 'StateSnapshot';

-- 生命周期推导的输入：取法同 world_v03_readers.lifecycle_events，另带 recorded_at 以便按写入时刻截断
SELECT json_build_object('t', 'lifecycle', 'object_id', hit.object_id, 'event_id', e.event_id,
                         'contract_version', e.contract_version, 'action', r.action_type, 'outcome', e.outcome,
                         'disposition', e.disposition, 'supersedes_event_id', e.supersedes_event_id,
                         'candidate', COALESCE(e.detail ? 'candidate', false),
                         'guards', CASE WHEN e.detail ? 'round_complete'
                                        THEN jsonb_build_object('round_complete', e.detail->'round_complete') END,
                         'recorded_at', e.recorded_at)
  FROM (SELECT s.scope_id, s.event_id, s.object_id FROM gov_world_event_subjects s
         WHERE s.scope_id = :'prod_scope' AND s.ordinal = 0
        UNION
        SELECT s.scope_id, s.event_id, s.object_id FROM gov_world_event_subjects s
          JOIN gov_world_events k ON k.scope_id = s.scope_id AND k.event_id = s.event_id
         WHERE s.scope_id = :'prod_scope' AND s.ordinal = 1 AND k.kind = 'review.confirmed') hit
  JOIN gov_world_events e ON e.scope_id = hit.scope_id AND e.event_id = hit.event_id
  JOIN gov_action_receipts r ON r.scope_id = e.scope_id AND r.receipt_id = e.action_id
 ORDER BY e.recorded_at, e.event_id;

-- 写入一：外部事件。主体是 subject_refs 第一项；第一项是快照里的问题组件时另给快照的主体。
SELECT json_build_object('t', 'event', 'event_id', e.event_id, 'receipt_id', e.action_id, 'category', e.category,
                         'contract_version', e.contract_version, 'principal_id', e.principal_id,
                         'recorded_at', e.recorded_at, 'supersedes_event_id', e.supersedes_event_id,
                         'subject_id', e.subject_refs->0->>'object_id',
                         'snapshot_subject_id', (SELECT r.payload->'subject_ref'->>'object_id'
                                                   FROM gov_object_revisions r
                                                  WHERE r.scope_id = e.scope_id
                                                    AND r.revision_id::text = e.subject_refs->0->>'revision_id'
                                                    AND EXISTS (
                                                        SELECT 1 FROM jsonb_array_elements(
                                                            CASE WHEN jsonb_typeof(r.payload->'blocks'->(e.subject_refs->0->>'block')
                                                                                   ->'components') = 'array'
                                                                 THEN r.payload->'blocks'->(e.subject_refs->0->>'block')->'components'
                                                                 ELSE '[]' END) c
                                                         WHERE c->>'id' = e.subject_refs->0->>'component'
                                                           AND c->>'type' = 'issue')),
                         'refs', CASE WHEN jsonb_typeof(e.content->'refs') = 'array'
                                      THEN jsonb_array_length(e.content->'refs') ELSE 0 END,
                         'artifacts', CASE WHEN jsonb_typeof(e.content->'artifacts') = 'array'
                                           THEN jsonb_array_length(e.content->'artifacts') ELSE 0 END)
  FROM gov_world_events e
 WHERE e.scope_id = :'prod_scope' AND e.kind = 'event.recorded' AND e.recorded_at >= :'since';

-- 写入二：状态快照修订。块的 refs、artifacts 逐块计数后求和；source_event_refs 另计。
SELECT json_build_object('t', 'snapshot', 'revision_id', r.revision_id, 'object_id', r.object_id,
                         'object_version', r.object_version, 'receipt_id', r.action_id, 'principal_id', r.recorded_by,
                         'recorded_at', r.valid_from, 'payload_type', r.payload->>'payload_type',
                         'subject_id', r.payload->'subject_ref'->>'object_id',
                         'refs', (SELECT COALESCE(sum(CASE WHEN jsonb_typeof(b.value->'refs') = 'array'
                                                           THEN jsonb_array_length(b.value->'refs') ELSE 0 END), 0)
                                    FROM jsonb_each(CASE WHEN jsonb_typeof(r.payload->'blocks') = 'object'
                                                         THEN r.payload->'blocks' ELSE '{}' END) b),
                         'artifacts', (SELECT COALESCE(sum(CASE WHEN jsonb_typeof(b.value->'artifacts') = 'array'
                                                                THEN jsonb_array_length(b.value->'artifacts') ELSE 0 END), 0)
                                         FROM jsonb_each(CASE WHEN jsonb_typeof(r.payload->'blocks') = 'object'
                                                              THEN r.payload->'blocks' ELSE '{}' END) b),
                         'source_event_refs', CASE WHEN jsonb_typeof(r.payload->'source_event_refs') = 'array'
                                                   THEN jsonb_array_length(r.payload->'source_event_refs') ELSE 0 END)
  FROM gov_object_revisions r JOIN gov_objects o ON o.scope_id = r.scope_id AND o.object_id = r.object_id
 WHERE r.scope_id = :'prod_scope' AND o.object_type = 'StateSnapshot' AND r.valid_from >= :'since';

-- 读到：since 之后每次取上下文留下（没被裁掉）的事件与快照条目，键形如 event:<id>、snapshot:<对象>@<版本>。
-- 形成时带入的也算读到：carried:event:<id> 是带入问题的处置事件，carried:review:<对象>@<版本> 是公司复盘快照。
SELECT json_build_object('t', 'read', 'context_pack_id', c.context_pack_id, 'principal_id', c.principal_id,
                         'at', c.created_at,
                         'key', CASE WHEN item->>'key' LIKE 'carried:event:%' THEN substr(item->>'key', 9)
                                     WHEN item->>'key' LIKE 'carried:review:%' THEN 'snapshot:' || substr(item->>'key', 16)
                                     ELSE item->>'key' END)
  FROM gov_world_context_packs c
 CROSS JOIN LATERAL jsonb_array_elements(CASE WHEN jsonb_typeof(c.plan->'taken') = 'array'
                                              THEN c.plan->'taken' ELSE '[]' END) item
 WHERE c.scope_id = :'prod_scope' AND c.created_at >= :'since'
   AND (item->>'kind' IN ('event', 'snapshot') OR item->>'key' LIKE 'carried:event:%'
        OR item->>'key' LIKE 'carried:review:%');

-- 被引用（事件引用）：since 之后任一事件的 content.refs、subject_refs 里的事件与对象版本
SELECT json_build_object('t', 'cite', 'by_id', e.event_id, 'receipt_id', e.action_id, 'principal_id', e.principal_id,
                         'at', e.recorded_at,
                         'via', src.via,
                         'target', CASE WHEN src.ref ? 'event_id' THEN 'event:' || (src.ref->>'event_id')
                                        ELSE 'object:' || (src.ref->>'object_id') || '@' || (src.ref->>'object_version') END)
  FROM gov_world_events e
 CROSS JOIN LATERAL (
       SELECT 'event_refs' AS via, ref FROM jsonb_array_elements(CASE WHEN jsonb_typeof(e.content->'refs') = 'array'
                                                                       THEN e.content->'refs' ELSE '[]' END) ref
       UNION ALL
       SELECT 'event_subject', ref FROM jsonb_array_elements(e.subject_refs) ref) src
 WHERE e.scope_id = :'prod_scope' AND e.recorded_at >= :'since'
   AND jsonb_typeof(src.ref) = 'object' AND (src.ref ? 'event_id' OR src.ref ? 'object_version');

-- 被引用（快照引用）：since 之后每个快照修订的来源事件、块内与组件里的引用
SELECT json_build_object('t', 'cite', 'by_id', r.revision_id, 'receipt_id', r.action_id, 'principal_id', r.recorded_by,
                         'at', r.valid_from,
                         'via', src.via,
                         'target', CASE WHEN jsonb_typeof(src.ref) = 'string' THEN src.ref #>> '{}'
                                        WHEN src.ref ? 'event_id' THEN 'event:' || (src.ref->>'event_id')
                                        ELSE 'object:' || (src.ref->>'object_id') || '@' || (src.ref->>'object_version') END)
  FROM gov_object_revisions r JOIN gov_objects o ON o.scope_id = r.scope_id AND o.object_id = r.object_id
 CROSS JOIN LATERAL (
       SELECT 'source_event_refs' AS via, ref
         FROM jsonb_array_elements(CASE WHEN jsonb_typeof(r.payload->'source_event_refs') = 'array'
                                        THEN r.payload->'source_event_refs' ELSE '[]' END) ref
       UNION ALL
       SELECT 'snapshot_block', ref
         FROM jsonb_each(CASE WHEN jsonb_typeof(r.payload->'blocks') = 'object' THEN r.payload->'blocks' ELSE '{}' END) b
        CROSS JOIN LATERAL jsonb_array_elements(CASE WHEN jsonb_typeof(b.value->'refs') = 'array'
                                                     THEN b.value->'refs' ELSE '[]' END) ref
       UNION ALL
       SELECT 'snapshot_component', ref
         FROM jsonb_each(CASE WHEN jsonb_typeof(r.payload->'blocks') = 'object' THEN r.payload->'blocks' ELSE '{}' END) b
        CROSS JOIN LATERAL jsonb_array_elements(CASE WHEN jsonb_typeof(b.value->'components') = 'array'
                                                     THEN b.value->'components' ELSE '[]' END) c
        CROSS JOIN LATERAL jsonb_array_elements(CASE WHEN jsonb_typeof(c->'refs') = 'array'
                                                     THEN c->'refs' ELSE '[]' END) ref) src
 WHERE r.scope_id = :'prod_scope' AND o.object_type = 'StateSnapshot' AND r.valid_from >= :'since'
   AND (jsonb_typeof(src.ref) = 'string' OR (jsonb_typeof(src.ref) = 'object'
                                             AND (src.ref ? 'event_id' OR src.ref ? 'object_version')));

ROLLBACK;
