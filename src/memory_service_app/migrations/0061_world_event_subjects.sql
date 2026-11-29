-- 0061: 按对象查事件走 btree 索引（需求 A5）。
--
-- 为什么 0034 的 GIN 索引 ix_gov_world_events_subjects 用不上：gov_world_events 开着 FORCE ROW LEVEL SECURITY，
-- 策略条件是 gov_scope_matches(scope_id) OR gov_control_plane_on() 这类函数。PostgreSQL 对带安全屏障条件的表，
-- 只许 leakproof 的运算符下推成索引条件；jsonb 的 @>、->、->> 都不是 leakproof，uuid、text、timestamptz 的
-- 等值与比较是。结果是应用角色下 subject_refs @> ... 与 subject_refs->0->>'object_id' = ... 都落成
-- 「按 scope 扫全部事件再逐行过滤」，每读一个对象扫几遍（EXPLAIN 记录见需求 A5 的测量产物）。
--
-- 做法：事件的 subject_refs 每一项的 object_id 另存一行，键是 text 等值可走的 btree。
--   * ordinal 是该项在 subject_refs 里的下标（从 0 起）：读侧有的按「第一项」「第二项」找（生命周期、问题、复盘），
--     有的按「任一项」找（取事件、迟记），一张表两种都答得出。
--   * object_id 用 text 而不是 uuid：与 jsonb 里字符串的相等判断完全同义，不引入大小写或格式上的差别。
--   * 只收 object_id 是字符串的项；事件引用 {"event_id": ...}、组件引用之外的杂项不在其中，读侧本来就匹配不上它们。
-- 行由 gov_world_events 上的 AFTER INSERT 触发器写入，与事件同一事务、同一连接，所以不存在漏写的写入口
-- （world 0.1/0.2/0.3 的写路径、实验脚本、旧版二进制都一样）。事件本身不可变，这张表跟着只追加。
-- 历史事件在本迁移里回填。读侧改成按这张表取（不改任何接口语义）。
CREATE TABLE gov_world_event_subjects (
    scope_id uuid NOT NULL,
    event_id uuid NOT NULL,
    ordinal smallint NOT NULL CHECK (ordinal >= 0),
    object_id text NOT NULL,
    PRIMARY KEY (scope_id, event_id, ordinal),
    FOREIGN KEY (scope_id, event_id) REFERENCES gov_world_events (scope_id, event_id)
);
CREATE INDEX ix_gov_world_event_subjects_object
    ON gov_world_event_subjects (scope_id, object_id, ordinal, event_id);

ALTER TABLE gov_world_event_subjects ENABLE ROW LEVEL SECURITY;
ALTER TABLE gov_world_event_subjects FORCE ROW LEVEL SECURITY;
CREATE POLICY scope_fence ON gov_world_event_subjects
    USING (gov_scope_matches(scope_id) OR gov_control_plane_on())
    WITH CHECK (gov_scope_matches(scope_id) OR gov_control_plane_on());
-- 与 0050 对 gov_world_events 的限制一致：任务绑定的来源通知读取模式下，不能直接读这张表。
CREATE POLICY gov_world_event_subjects_notice_purpose ON gov_world_event_subjects AS RESTRICTIVE FOR SELECT
    USING (NOT gov_source_notice_read_mode() OR gov_source_notice_internal_on());
CREATE TRIGGER write_capability BEFORE INSERT OR UPDATE ON gov_world_event_subjects
    FOR EACH ROW EXECUTE FUNCTION gov_require_runtime_capability();
CREATE TRIGGER reject_mutation BEFORE UPDATE OR DELETE ON gov_world_event_subjects
    FOR EACH ROW EXECUTE FUNCTION gov_reject_mutation();

-- 谁能写事件，谁就必须能写这张索引表（触发器以调用者身份写）；只读的角色（0037 那一类）仍然只读。
DO $grants$
DECLARE grantee_name text;
BEGIN
    FOR grantee_name IN
        SELECT DISTINCT grantee FROM information_schema.role_table_grants
         WHERE table_schema='public' AND table_name='gov_world_events'
           AND privilege_type='SELECT' AND grantee <> CURRENT_USER AND grantee <> 'PUBLIC'
    LOOP
        EXECUTE format('GRANT SELECT ON gov_world_event_subjects TO %I', grantee_name);
    END LOOP;
    FOR grantee_name IN
        SELECT DISTINCT grantee FROM information_schema.role_table_grants
         WHERE table_schema='public' AND table_name='gov_world_events'
           AND privilege_type='INSERT' AND grantee <> CURRENT_USER AND grantee <> 'PUBLIC'
    LOOP
        EXECUTE format('GRANT INSERT ON gov_world_event_subjects TO %I', grantee_name);
    END LOOP;
END
$grants$;

CREATE FUNCTION gov_world_event_index_subjects() RETURNS trigger
LANGUAGE plpgsql AS $index_subjects$
BEGIN
    INSERT INTO public.gov_world_event_subjects (scope_id, event_id, ordinal, object_id)
    SELECT NEW.scope_id, NEW.event_id, (item.position - 1)::smallint, item.ref->>'object_id'
      FROM jsonb_array_elements(NEW.subject_refs) WITH ORDINALITY AS item(ref, position)
     WHERE jsonb_typeof(item.ref->'object_id') = 'string';
    RETURN NULL;
END
$index_subjects$;
-- 先建触发器再回填：建触发器要对事件表加 SHARE ROW EXCLUSIVE 锁，持到迁移事务结束，
-- 回填读到的就是全部已提交的历史事件，之后的新事件由触发器写入，不会漏也不会重。
CREATE TRIGGER index_subjects AFTER INSERT ON gov_world_events
    FOR EACH ROW EXECUTE FUNCTION gov_world_event_index_subjects();

-- 回填：属主在 FORCE RLS 下要走控制面通道才看得见全部 scope 的行（同 0018 的登记回填）。
SELECT set_config('app.gov_control_plane', 'on', true);
SELECT set_config('app.runtime_write_capability', 'world-runtime-a1', true);
INSERT INTO gov_world_event_subjects (scope_id, event_id, ordinal, object_id)
SELECT e.scope_id, e.event_id, (item.position - 1)::smallint, item.ref->>'object_id'
  FROM gov_world_events e
 CROSS JOIN LATERAL jsonb_array_elements(e.subject_refs) WITH ORDINALITY AS item(ref, position)
 WHERE jsonb_typeof(item.ref->'object_id') = 'string';
-- 迁移器把所有待应用的迁移放在同一个事务里，别让后面的迁移继承这两个事务内开关。
SELECT set_config('app.gov_control_plane', '', true);
SELECT set_config('app.runtime_write_capability', '', true);
