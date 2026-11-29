-- 0064: 事件被哪些事件引用（需求 A15）。
--
-- 读一条事件时要给出 content.refs 引用它的事件（例如代录说明引用它代录的原事件）。按 content->'refs' @> 找会落成
-- 「按 scope 扫全部事件再逐行过滤」，原因同 0061：gov_world_events 开着 FORCE ROW LEVEL SECURITY，jsonb 运算符不是
-- leakproof，推不到安全屏障下面。做法也同 0061：content.refs 里每个事件引用另存一行，按被引用的事件 id 走 btree。
--   * cited_event_id 用 text：与 jsonb 里字符串的相等判断完全同义，content->'refs' @> [{"event_id": ...}] 能原样换成它。
--   * 只收 event_id 是字符串的项；对象、块、组件引用不在其中。同一条事件重复引用同一事件只记一行。
-- 行由 gov_world_events 上的 AFTER INSERT 触发器写入，与事件同一事务；事件不可变，这张表跟着只追加。历史事件在本迁移里回填。
CREATE TABLE gov_world_event_citations (
    scope_id uuid NOT NULL,
    event_id uuid NOT NULL,
    cited_event_id text NOT NULL,
    PRIMARY KEY (scope_id, event_id, cited_event_id),
    FOREIGN KEY (scope_id, event_id) REFERENCES gov_world_events (scope_id, event_id)
);
CREATE INDEX ix_gov_world_event_citations_cited
    ON gov_world_event_citations (scope_id, cited_event_id, event_id);

ALTER TABLE gov_world_event_citations ENABLE ROW LEVEL SECURITY;
ALTER TABLE gov_world_event_citations FORCE ROW LEVEL SECURITY;
CREATE POLICY scope_fence ON gov_world_event_citations
    USING (gov_scope_matches(scope_id) OR gov_control_plane_on())
    WITH CHECK (gov_scope_matches(scope_id) OR gov_control_plane_on());
CREATE POLICY gov_world_event_citations_notice_purpose ON gov_world_event_citations AS RESTRICTIVE FOR SELECT
    USING (NOT gov_source_notice_read_mode() OR gov_source_notice_internal_on());
CREATE TRIGGER write_capability BEFORE INSERT OR UPDATE ON gov_world_event_citations
    FOR EACH ROW EXECUTE FUNCTION gov_require_runtime_capability();
CREATE TRIGGER reject_mutation BEFORE UPDATE OR DELETE ON gov_world_event_citations
    FOR EACH ROW EXECUTE FUNCTION gov_reject_mutation();

-- 授权同 0061：能写事件的角色能写这张表（触发器以调用者身份写），只读的角色只读。
DO $grants$
DECLARE grantee_name text;
BEGIN
    FOR grantee_name IN
        SELECT DISTINCT grantee FROM information_schema.role_table_grants
         WHERE table_schema='public' AND table_name='gov_world_events'
           AND privilege_type='SELECT' AND grantee <> CURRENT_USER AND grantee <> 'PUBLIC'
    LOOP
        EXECUTE format('GRANT SELECT ON gov_world_event_citations TO %I', grantee_name);
    END LOOP;
    FOR grantee_name IN
        SELECT DISTINCT grantee FROM information_schema.role_table_grants
         WHERE table_schema='public' AND table_name='gov_world_events'
           AND privilege_type='INSERT' AND grantee <> CURRENT_USER AND grantee <> 'PUBLIC'
    LOOP
        EXECUTE format('GRANT INSERT ON gov_world_event_citations TO %I', grantee_name);
    END LOOP;
END
$grants$;

CREATE FUNCTION gov_world_event_index_citations() RETURNS trigger
LANGUAGE plpgsql AS $index_citations$
BEGIN
    IF jsonb_typeof(NEW.content->'refs') = 'array' THEN
        INSERT INTO public.gov_world_event_citations (scope_id, event_id, cited_event_id)
        SELECT DISTINCT NEW.scope_id, NEW.event_id, ref->>'event_id'
          FROM jsonb_array_elements(NEW.content->'refs') AS ref
         WHERE jsonb_typeof(ref->'event_id') = 'string';
    END IF;
    RETURN NULL;
END
$index_citations$;
-- 先建触发器再回填，理由同 0061。
CREATE TRIGGER index_citations AFTER INSERT ON gov_world_events
    FOR EACH ROW EXECUTE FUNCTION gov_world_event_index_citations();

SELECT set_config('app.gov_control_plane', 'on', true);
SELECT set_config('app.runtime_write_capability', 'world-runtime-a1', true);
INSERT INTO gov_world_event_citations (scope_id, event_id, cited_event_id)
SELECT DISTINCT e.scope_id, e.event_id, ref->>'event_id'
  FROM gov_world_events e
 CROSS JOIN LATERAL jsonb_array_elements(
           CASE WHEN jsonb_typeof(e.content->'refs') = 'array' THEN e.content->'refs' ELSE '[]'::jsonb END) AS ref
 WHERE jsonb_typeof(ref->'event_id') = 'string';
SELECT set_config('app.gov_control_plane', '', true);
SELECT set_config('app.runtime_write_capability', '', true);
