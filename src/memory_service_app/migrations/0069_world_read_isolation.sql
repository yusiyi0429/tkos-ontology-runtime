-- 0069: 读隔离第一步的控制面底座（ADR-0029，#163）：读策略、读授权与读授权的撤销。不动任何业务表，也不改任何读面。
--
-- 三张表都只追加，ENABLE + FORCE ROW LEVEL SECURITY；scope 内可读，只有控制面能写（tkos-governed-control 的
-- install-read-policy、grant-read、revoke-read）：
--   * gov_read_policies：一个 scope 的读策略（tkos.read-policy/0.1），policy_seq 最大的一版生效。一个 scope 有没有这张表的
--     行，就是它开没开读隔离，同 0063 的 gov_structure_policies。没有行的 scope 照旧：scope 内有生效指派就能读全部。
--   * gov_read_grants：发给一个主体的显式读授权，范围是整个 scope、一个域或一个对象，到期时间必填。范围用两列各带外键，
--     库里就拒绝指向别的 scope、不存在的域或对象的授权。read_as（代读）只给 scope 级授权。
--   * gov_read_grant_revocations：撤销一条授权，一条授权至多撤一次。授权到期或有了撤销行就失效。
-- 记的是控制面操作人自报的名字（recorded_by、actor_label），同 gov_structure_changes 的控制面通道。
--
-- 授权同 0058：能读控制面事件的角色给三张表的 SELECT。之后的授权按 db_admin.expected_privileges：三张都是控制面表，
-- 应用角色只有 SELECT。

CREATE TABLE gov_read_policies (
    scope_id     uuid NOT NULL REFERENCES gov_scopes (scope_id),
    policy_seq   integer NOT NULL CHECK (policy_seq >= 1),
    content      jsonb NOT NULL CHECK (jsonb_typeof(content) = 'object'
                                       AND content->>'mode' IN ('shadow', 'enforce')),
    recorded_by  text NOT NULL CHECK (length(btrim(recorded_by)) BETWEEN 1 AND 200),
    reason       text NOT NULL CHECK (length(btrim(reason)) BETWEEN 5 AND 2000),
    recorded_at  timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (scope_id, policy_seq)
);

CREATE TABLE gov_read_grants (
    grant_id     uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    scope_id     uuid NOT NULL REFERENCES gov_scopes (scope_id),
    grantee_id   uuid NOT NULL,
    target_kind  text NOT NULL CHECK (target_kind IN ('scope', 'domain', 'object')),
    domain_id    uuid,
    object_id    uuid,
    level        text NOT NULL CHECK (level IN ('stub', 'formal', 'full')),
    read_as      boolean NOT NULL DEFAULT false,
    valid_from   timestamptz NOT NULL DEFAULT clock_timestamp(),
    valid_until  timestamptz NOT NULL,
    actor_label  text NOT NULL CHECK (length(btrim(actor_label)) BETWEEN 1 AND 200),
    reason       text NOT NULL CHECK (length(btrim(reason)) BETWEEN 5 AND 2000),
    recorded_at  timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (scope_id, grant_id),
    FOREIGN KEY (scope_id, grantee_id) REFERENCES gov_principals (scope_id, principal_id),
    FOREIGN KEY (scope_id, domain_id) REFERENCES gov_domains (scope_id, domain_id),
    FOREIGN KEY (scope_id, object_id) REFERENCES gov_objects (scope_id, object_id),
    CHECK (CASE target_kind
               WHEN 'scope' THEN domain_id IS NULL AND object_id IS NULL
               WHEN 'domain' THEN domain_id IS NOT NULL AND object_id IS NULL
               ELSE domain_id IS NULL AND object_id IS NOT NULL
           END),
    CHECK (valid_until > valid_from),
    -- 代读只给持 scope 级授权的服务主体。
    CHECK (NOT read_as OR target_kind = 'scope')
);
CREATE INDEX ix_gov_read_grants_grantee ON gov_read_grants (scope_id, grantee_id, valid_until);

CREATE TABLE gov_read_grant_revocations (
    scope_id     uuid NOT NULL,
    grant_id     uuid NOT NULL,
    actor_label  text NOT NULL CHECK (length(btrim(actor_label)) BETWEEN 1 AND 200),
    reason       text NOT NULL CHECK (length(btrim(reason)) BETWEEN 5 AND 2000),
    recorded_at  timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (scope_id, grant_id),
    FOREIGN KEY (scope_id, grant_id) REFERENCES gov_read_grants (scope_id, grant_id)
);

ALTER TABLE gov_read_policies ENABLE ROW LEVEL SECURITY;
ALTER TABLE gov_read_policies FORCE ROW LEVEL SECURITY;
CREATE POLICY gov_read_policies_scope ON gov_read_policies
    USING (gov_scope_matches(scope_id) OR gov_control_plane_on())
    WITH CHECK (gov_control_plane_on());

ALTER TABLE gov_read_grants ENABLE ROW LEVEL SECURITY;
ALTER TABLE gov_read_grants FORCE ROW LEVEL SECURITY;
CREATE POLICY gov_read_grants_scope ON gov_read_grants
    USING (gov_scope_matches(scope_id) OR gov_control_plane_on())
    WITH CHECK (gov_control_plane_on());

ALTER TABLE gov_read_grant_revocations ENABLE ROW LEVEL SECURITY;
ALTER TABLE gov_read_grant_revocations FORCE ROW LEVEL SECURITY;
CREATE POLICY gov_read_grant_revocations_scope ON gov_read_grant_revocations
    USING (gov_scope_matches(scope_id) OR gov_control_plane_on())
    WITH CHECK (gov_control_plane_on());

CREATE TRIGGER trg_gov_read_policies_append_only BEFORE UPDATE OR DELETE ON gov_read_policies
    FOR EACH ROW EXECUTE FUNCTION gov_reject_mutation();
CREATE TRIGGER trg_gov_read_grants_append_only BEFORE UPDATE OR DELETE ON gov_read_grants
    FOR EACH ROW EXECUTE FUNCTION gov_reject_mutation();
CREATE TRIGGER trg_gov_read_grant_revocations_append_only BEFORE UPDATE OR DELETE ON gov_read_grant_revocations
    FOR EACH ROW EXECUTE FUNCTION gov_reject_mutation();

DO $grants$
DECLARE grantee_name text;
BEGIN
    FOR grantee_name IN
        SELECT DISTINCT grantee FROM information_schema.role_table_grants
         WHERE table_schema='public' AND table_name='gov_protocol_control_events' AND privilege_type='SELECT'
           AND grantee <> CURRENT_USER AND grantee <> 'PUBLIC'
    LOOP
        EXECUTE format('GRANT SELECT ON gov_read_policies, gov_read_grants, gov_read_grant_revocations TO %I',
                       grantee_name);
    END LOOP;
END
$grants$;
