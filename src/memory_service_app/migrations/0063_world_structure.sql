-- 0063: 结构管理的底座（ADR-0022 决定二、五、七）：结构策略、变更记录、名册历史与写入栅栏。
--
-- 三张表都只追加，ENABLE + FORCE ROW LEVEL SECURITY：
--   * gov_structure_policies：一个 scope 谁凭哪个位置可以做哪几种结构步骤。scope 内可读，只有控制面能写
--     （tkos-governed-control install-structure-policy）。一个 scope 有没有这张表的行，就是它有没有交给结构核心。
--   * gov_structure_changes：一次结构变更一行（谁、经哪个入口、何时、请求摘要、确认原话、理由、逐步的改动、推进后的
--     auth_epoch）。change_id 也是幂等键；txid 记下写它的事务，栅栏只认本事务记下的变更。
--   * gov_roster_history：gov_principals、gov_role_assignments 每一次 INSERT、UPDATE、DELETE 的改前改后，挂在本事务
--     声明的变更名下；没声明的 change_id 为空（读侧标「未经登记」）。gov_domains 本来就只追加，行就是历史，不进这张表。
--
-- 触发器以调用者身份运行，不是 SECURITY DEFINER：
--   * gov_structure_change_for(scope_id) 判定这次写入挂在哪个变更名下。事务没声明 app.structure_change_id 时，scope
--     有结构策略就拒绝（55000），没有就返回 NULL；声明了，就必须是本 scope、本事务记下的那一行，否则同样拒绝。
--   * gov_principals、gov_role_assignments 写完一行先判栅栏，再记历史；UPDATE 而行没变的不记历史，栅栏照判。
--     删行同样对待（new_row 为空）：结构核心自己从不删行，但库 owner 手工删的也要留痕，交了接的 scope 上照样被拒。
--   * gov_domains 插入之前只判栅栏。gov_activation_policies 不挂：已有域换策略仍是控制面的事。
-- 栅栏的性质同 0018 的 app.runtime_write_capability：拦的是走错路的写入方（交接之后还在跑的三个旧脚本、夹具式的
-- 直写），不是对抗任意 SQL 的安全边界——应用角色自己就能设这个 GUC、插变更行。
--
-- 不回填历史：本迁移之前对这两张表的改动没有历史，之前的状态就是迁移时的行本身。
--
-- 授权：凡是能写三张身份表任一张的角色，这里就给它两张策略与变更表的 SELECT（栅栏要读），能写主体或指派的另给历史表的
-- INSERT（触发器以它的身份写）；只能读身份表的角色什么都不加（0037 修过的那一类）。这样本迁移装上之后、发布的授权步骤
-- 跑之前，应用角色原有的写入不会因为缺权限而失败。之后的授权按 db_admin.expected_privileges：策略表是控制面表（只
-- SELECT），另两张是 gov_ 的默认类（SELECT、INSERT）。

CREATE TABLE gov_structure_policies (
    scope_id     uuid NOT NULL REFERENCES gov_scopes (scope_id),
    policy_seq   integer NOT NULL CHECK (policy_seq >= 1),
    content      jsonb NOT NULL CHECK (jsonb_typeof(content) = 'object'),
    recorded_by  text NOT NULL CHECK (btrim(recorded_by) <> ''),
    reason       text NOT NULL CHECK (btrim(reason) <> ''),
    recorded_at  timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (scope_id, policy_seq)
);

CREATE TABLE gov_structure_changes (
    change_id           uuid PRIMARY KEY,
    scope_id            uuid NOT NULL REFERENCES gov_scopes (scope_id),
    channel             text NOT NULL CHECK (channel IN ('structure_interface', 'control_plane')),
    actor_principal_id  uuid,
    actor_label         text CHECK (actor_label IS NULL OR length(btrim(actor_label)) BETWEEN 1 AND 200),
    request_digest      text NOT NULL CHECK (request_digest ~ '^[0-9a-f]{64}$'),
    confirmation        jsonb CHECK (confirmation IS NULL OR jsonb_typeof(confirmation) = 'object'),
    reason              text NOT NULL CHECK (length(btrim(reason)) BETWEEN 5 AND 2000),
    steps               jsonb NOT NULL CHECK (jsonb_typeof(steps) = 'array' AND steps <> '[]'::jsonb),
    baseline            jsonb NOT NULL CHECK (jsonb_typeof(baseline) = 'object'),
    auth_epoch          bigint NOT NULL CHECK (auth_epoch >= 1),
    txid                bigint NOT NULL DEFAULT txid_current(),
    recorded_at         timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (scope_id, change_id),
    FOREIGN KEY (scope_id, actor_principal_id) REFERENCES gov_principals (scope_id, principal_id),
    -- 结构接口：准备它的人提交，带他在对话里的确认原话；控制面：主机上的人自报的名字，没有主体。
    CHECK (CASE channel
               WHEN 'structure_interface'
                   THEN actor_principal_id IS NOT NULL AND confirmation IS NOT NULL AND actor_label IS NULL
               ELSE actor_principal_id IS NULL AND actor_label IS NOT NULL
           END)
);

CREATE TABLE gov_roster_history (
    history_seq  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    scope_id     uuid NOT NULL,
    table_name   text NOT NULL CHECK (table_name IN ('gov_principals', 'gov_role_assignments')),
    row_id       uuid NOT NULL,
    op           text NOT NULL CHECK (op IN ('INSERT', 'UPDATE', 'DELETE')),
    old_row      jsonb,
    new_row      jsonb,
    change_id    uuid,
    recorded_at  timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK ((op = 'INSERT') = (old_row IS NULL)),
    CHECK ((op = 'DELETE') = (new_row IS NULL)),
    FOREIGN KEY (scope_id, change_id) REFERENCES gov_structure_changes (scope_id, change_id)
);
CREATE INDEX ix_gov_roster_history_row ON gov_roster_history (scope_id, row_id, history_seq);
CREATE INDEX ix_gov_roster_history_change ON gov_roster_history (scope_id, change_id) WHERE change_id IS NOT NULL;

ALTER TABLE gov_structure_policies ENABLE ROW LEVEL SECURITY;
ALTER TABLE gov_structure_policies FORCE ROW LEVEL SECURITY;
CREATE POLICY gov_structure_policies_scope ON gov_structure_policies
    USING (gov_scope_matches(scope_id) OR gov_control_plane_on())
    WITH CHECK (gov_control_plane_on());

ALTER TABLE gov_structure_changes ENABLE ROW LEVEL SECURITY;
ALTER TABLE gov_structure_changes FORCE ROW LEVEL SECURITY;
CREATE POLICY gov_structure_changes_scope ON gov_structure_changes
    USING (gov_scope_matches(scope_id) OR gov_control_plane_on())
    WITH CHECK (gov_scope_matches(scope_id) OR gov_control_plane_on());

ALTER TABLE gov_roster_history ENABLE ROW LEVEL SECURITY;
ALTER TABLE gov_roster_history FORCE ROW LEVEL SECURITY;
CREATE POLICY gov_roster_history_scope ON gov_roster_history
    USING (gov_scope_matches(scope_id) OR gov_control_plane_on())
    WITH CHECK (gov_scope_matches(scope_id) OR gov_control_plane_on());

CREATE TRIGGER trg_gov_structure_policies_append_only BEFORE UPDATE OR DELETE ON gov_structure_policies
    FOR EACH ROW EXECUTE FUNCTION gov_reject_mutation();
CREATE TRIGGER trg_gov_structure_changes_append_only BEFORE UPDATE OR DELETE ON gov_structure_changes
    FOR EACH ROW EXECUTE FUNCTION gov_reject_mutation();
CREATE TRIGGER trg_gov_roster_history_append_only BEFORE UPDATE OR DELETE ON gov_roster_history
    FOR EACH ROW EXECUTE FUNCTION gov_reject_mutation();

DO $grants$
DECLARE grantee_name text;
BEGIN
    FOR grantee_name IN
        SELECT DISTINCT grantee FROM information_schema.role_table_grants
         WHERE table_schema='public' AND table_name IN ('gov_principals', 'gov_role_assignments', 'gov_domains')
           AND privilege_type IN ('INSERT', 'UPDATE', 'DELETE') AND grantee <> CURRENT_USER AND grantee <> 'PUBLIC'
    LOOP
        EXECUTE format('GRANT SELECT ON gov_structure_policies, gov_structure_changes TO %I', grantee_name);
    END LOOP;
    FOR grantee_name IN
        SELECT DISTINCT grantee FROM information_schema.role_table_grants
         WHERE table_schema='public' AND table_name IN ('gov_principals', 'gov_role_assignments')
           AND privilege_type IN ('INSERT', 'UPDATE', 'DELETE') AND grantee <> CURRENT_USER AND grantee <> 'PUBLIC'
    LOOP
        EXECUTE format('GRANT INSERT ON gov_roster_history TO %I', grantee_name);
    END LOOP;
END
$grants$;

CREATE FUNCTION gov_structure_change_for(row_scope uuid) RETURNS uuid
LANGUAGE plpgsql AS $structure_change_for$
DECLARE
    declared text := NULLIF(current_setting('app.structure_change_id', true), '');
    found uuid;
BEGIN
    IF declared IS NULL THEN
        IF EXISTS (SELECT 1 FROM public.gov_structure_policies WHERE scope_id = row_scope) THEN
            RAISE EXCEPTION 'scope % is managed by the structure core: change its principals, role assignments and domains with tkos-governed-control structure-apply', row_scope
                USING ERRCODE = '55000';
        END IF;
        RETURN NULL;
    END IF;
    IF declared ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' THEN
        SELECT change_id INTO found FROM public.gov_structure_changes
         WHERE scope_id = row_scope AND change_id = declared::uuid AND txid = txid_current();
    END IF;
    IF found IS NULL THEN
        RAISE EXCEPTION 'structure change % was not recorded for scope % in this transaction: write the roster with tkos-governed-control structure-apply', declared, row_scope
            USING ERRCODE = '55000';
    END IF;
    RETURN found;
END
$structure_change_for$;

-- 触发器参数是这张表的主键列名，历史行的 row_id 取它。
CREATE FUNCTION gov_roster_history_capture() RETURNS trigger
LANGUAGE plpgsql AS $roster_history_capture$
DECLARE
    before_row jsonb := CASE WHEN TG_OP <> 'INSERT' THEN to_jsonb(OLD) END;
    after_row jsonb := CASE WHEN TG_OP <> 'DELETE' THEN to_jsonb(NEW) END;
    written jsonb := coalesce(after_row, before_row);
    change uuid := public.gov_structure_change_for((written ->> 'scope_id')::uuid);
BEGIN
    IF before_row IS NOT DISTINCT FROM after_row THEN
        RETURN NULL;
    END IF;
    INSERT INTO public.gov_roster_history (scope_id, table_name, row_id, op, old_row, new_row, change_id)
    VALUES ((written ->> 'scope_id')::uuid, TG_TABLE_NAME, (written ->> TG_ARGV[0])::uuid, TG_OP, before_row, after_row,
            change);
    RETURN NULL;
END
$roster_history_capture$;

CREATE FUNCTION gov_domains_structure_fence() RETURNS trigger
LANGUAGE plpgsql AS $domains_structure_fence$
BEGIN
    PERFORM public.gov_structure_change_for(NEW.scope_id);
    RETURN NEW;
END
$domains_structure_fence$;

CREATE TRIGGER trg_gov_principals_roster_history AFTER INSERT OR UPDATE OR DELETE ON gov_principals
    FOR EACH ROW EXECUTE FUNCTION gov_roster_history_capture('principal_id');
CREATE TRIGGER trg_gov_role_assignments_roster_history AFTER INSERT OR UPDATE OR DELETE ON gov_role_assignments
    FOR EACH ROW EXECUTE FUNCTION gov_roster_history_capture('assignment_id');
CREATE TRIGGER trg_gov_domains_structure_fence BEFORE INSERT ON gov_domains
    FOR EACH ROW EXECUTE FUNCTION gov_domains_structure_fence();
