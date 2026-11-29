-- 0070: 上下文包的保留期（ADR-0030，取代 ADR-0007 的「只增不删」）。
--
-- 整包在热库留保留期（控制面每次清理时给天数，默认 90 天），到期整行删除；删之前每个包有一行索引，索引表不删，
-- 回答「那次给 Agent 看了什么」靠索引里的引用清单重建（包里的块、快照、事件都带钉定引用，被引用的修订与事件不可变）。
--
-- 两张表都只追加，ENABLE + FORCE ROW LEVEL SECURITY：
--   * gov_world_context_pack_index：一个包一行。提问原文不存，它的摘要也不存：短提问的摘要可以穷举反推，存了等于存原文。
--     content_digest 是 pack、plan、coverage、budget 四列合起来按 world-json-v1 的摘要，用来核对整包没变、或一份库外副本
--     是不是原包；coverage 只留六问各自答没答，不留缺口与依据的文字。refs 是包给 Agent 看过的引用
--     （world_context_pack_index.citations），排好序、去重的 text[]。refs 上不建索引：「哪些包引用了某个 ref」只在以后的
--     擦除里由控制面偶尔问一次，扫这个 scope 的索引行即可；数组运算符不是 leakproof，在 RLS 下推不到安全屏障下面
--     （同 0061、0064 的说明），建了 GIN 也用不上。按引用另开一张表走 btree 能答得快，但每包要多三四十行和两个 btree，
--     留下的比它替代的整包还大（ADR-0030 的实测）。取上下文在落包的同一事务里写（world_v03_context），本迁移之前的包
--     和 0.1、0.2 的取上下文落的包由控制面 backfill-context-pack-index 补（摘要要按 canon 算，SQL 算不了）。
--     与包同权：scope 内可读可写，同 0036 对包表的做法。
--   * gov_world_context_pack_purges：控制面 purge-context-packs --apply 每次一行，txid 记下写它的事务。txid 由插入触发器
--     定成 txid_current()，插入时给的值不算：否则属主预先写一行、填一个以后的事务号，就能给那个事务放行。scope 内可读，
--     只有控制面能写（同 0063 的结构策略表）。
--
-- 包表的 UPDATE、DELETE 触发器从 gov_reject_mutation() 换成 gov_world_context_pack_gate()：UPDATE 一律拒绝；DELETE
-- 只在放行理由成立时放行，现在只有一个理由，即到期清理（gov_world_context_pack_purge_allows）：控制面身份，本事务给这个
-- scope 记了一行清理，包早于那一行的 older_than，且它的索引行在。以后的擦除迁移在闸门里加第二个理由，不另换触发器。
-- 拒绝时的报错与 SQLSTATE 同 gov_reject_mutation()（55000），已有的「连属主也改不了」验收照样成立。
-- 索引里的 content_digest 与整包一致由清理命令在删之前逐包核（SQL 算不了 canon），对不上的包跳过不删。
--
-- 授权：迁移里只补到「与包同权」，同 0061 的做法：能读包的角色能读索引，能写包的角色能写它（取上下文以应用角色的
-- 身份写）；清理表不在迁移里授权。之后按 db_admin.expected_privileges：清理表是控制面表（只 SELECT），索引表是 gov_
-- 的默认类（SELECT、INSERT）。应用角色仍然没有任何表的 DELETE。

CREATE TABLE gov_world_context_pack_index (
    context_pack_id  uuid PRIMARY KEY,
    scope_id         uuid NOT NULL,
    principal_id     uuid NOT NULL,
    object_id        uuid NOT NULL,
    created_at       timestamptz NOT NULL,
    coverage         jsonb NOT NULL CHECK (jsonb_typeof(coverage) = 'object'),
    used_chars       integer NOT NULL CHECK (used_chars >= 0),
    content_digest   text NOT NULL CHECK (content_digest ~ '^[0-9a-f]{64}$'),
    refs             text[] NOT NULL CHECK (cardinality(refs) > 0 AND array_position(refs, NULL) IS NULL),
    UNIQUE (scope_id, context_pack_id),
    FOREIGN KEY (scope_id, principal_id) REFERENCES gov_principals (scope_id, principal_id),
    FOREIGN KEY (scope_id, object_id) REFERENCES gov_objects (scope_id, object_id)
);

CREATE TABLE gov_world_context_pack_purges (
    purge_id     uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    scope_id     uuid NOT NULL REFERENCES gov_scopes (scope_id),
    older_than   timestamptz NOT NULL,
    row_count    integer NOT NULL CHECK (row_count >= 0),
    txid         bigint NOT NULL,
    actor_label  text NOT NULL CHECK (length(btrim(actor_label)) BETWEEN 1 AND 200),
    reason       text NOT NULL CHECK (length(btrim(reason)) BETWEEN 5 AND 2000),
    recorded_at  timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (scope_id, purge_id)
);
CREATE INDEX ix_gov_world_context_pack_purges_txid ON gov_world_context_pack_purges (scope_id, txid);

ALTER TABLE gov_world_context_pack_index ENABLE ROW LEVEL SECURITY;
ALTER TABLE gov_world_context_pack_index FORCE ROW LEVEL SECURITY;
CREATE POLICY scope_fence ON gov_world_context_pack_index
    USING (gov_scope_matches(scope_id) OR gov_control_plane_on())
    WITH CHECK (gov_scope_matches(scope_id) OR gov_control_plane_on());
CREATE TRIGGER write_capability BEFORE INSERT OR UPDATE ON gov_world_context_pack_index
    FOR EACH ROW EXECUTE FUNCTION gov_require_runtime_capability();
CREATE TRIGGER reject_mutation BEFORE UPDATE OR DELETE ON gov_world_context_pack_index
    FOR EACH ROW EXECUTE FUNCTION gov_reject_mutation();

ALTER TABLE gov_world_context_pack_purges ENABLE ROW LEVEL SECURITY;
ALTER TABLE gov_world_context_pack_purges FORCE ROW LEVEL SECURITY;
CREATE POLICY gov_world_context_pack_purges_scope ON gov_world_context_pack_purges
    USING (gov_scope_matches(scope_id) OR gov_control_plane_on())
    WITH CHECK (gov_control_plane_on());
CREATE TRIGGER trg_gov_world_context_pack_purges_append_only BEFORE UPDATE OR DELETE ON gov_world_context_pack_purges
    FOR EACH ROW EXECUTE FUNCTION gov_reject_mutation();

-- 清理行只给写它的事务放行：txid 一律取本事务的，插入时给的值不算。
CREATE FUNCTION gov_world_context_pack_purge_txid() RETURNS trigger
LANGUAGE plpgsql AS $purge_txid$
BEGIN
    NEW.txid := txid_current();
    RETURN NEW;
END
$purge_txid$;
CREATE TRIGGER trg_gov_world_context_pack_purges_txid BEFORE INSERT ON gov_world_context_pack_purges
    FOR EACH ROW EXECUTE FUNCTION gov_world_context_pack_purge_txid();

DO $grants$
DECLARE grantee_name text;
BEGIN
    FOR grantee_name IN
        SELECT DISTINCT grantee FROM information_schema.role_table_grants
         WHERE table_schema='public' AND table_name='gov_world_context_packs'
           AND privilege_type='SELECT' AND grantee <> CURRENT_USER AND grantee <> 'PUBLIC'
    LOOP
        EXECUTE format('GRANT SELECT ON gov_world_context_pack_index TO %I', grantee_name);
    END LOOP;
    FOR grantee_name IN
        SELECT DISTINCT grantee FROM information_schema.role_table_grants
         WHERE table_schema='public' AND table_name='gov_world_context_packs'
           AND privilege_type='INSERT' AND grantee <> CURRENT_USER AND grantee <> 'PUBLIC'
    LOOP
        EXECUTE format('GRANT INSERT ON gov_world_context_pack_index TO %I', grantee_name);
    END LOOP;
END
$grants$;

-- 到期清理放不放行这一行。以调用者身份运行：清理命令是库属主，自己就读得到清理表与索引表。
CREATE FUNCTION gov_world_context_pack_purge_allows(row_scope uuid, row_pack uuid, row_created timestamptz)
RETURNS boolean
LANGUAGE sql AS $purge_allows$
    SELECT public.gov_control_plane_on()
       AND EXISTS (SELECT 1 FROM public.gov_world_context_pack_purges p
                    WHERE p.scope_id = row_scope AND p.txid = txid_current() AND row_created < p.older_than)
       AND EXISTS (SELECT 1 FROM public.gov_world_context_pack_index i
                    WHERE i.scope_id = row_scope AND i.context_pack_id = row_pack)
$purge_allows$;

CREATE FUNCTION gov_world_context_pack_gate() RETURNS trigger
LANGUAGE plpgsql AS $context_pack_gate$
BEGIN
    IF TG_OP = 'DELETE'
       AND public.gov_world_context_pack_purge_allows(OLD.scope_id, OLD.context_pack_id, OLD.created_at) THEN
        RETURN OLD;
    END IF;
    RAISE EXCEPTION 'governed append-only table % rejects %', TG_TABLE_NAME, TG_OP
        USING ERRCODE = '55000';
END
$context_pack_gate$;

DROP TRIGGER reject_mutation ON gov_world_context_packs;
CREATE TRIGGER mutation_gate BEFORE UPDATE OR DELETE ON gov_world_context_packs
    FOR EACH ROW EXECUTE FUNCTION gov_world_context_pack_gate();
