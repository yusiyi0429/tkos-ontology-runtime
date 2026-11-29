"""world-02：调整已在运行的 scope 里已有主体在已有域里的角色（加、撤）。

add_principals.py 只建新主体，add_domains.py 只在新加的域里给已有主体加角色；已有域里换人持某个角色（例如把一个域的
DOMAIN_DRI 从一个人换到另一个人）用这里。与 provision.py 同一套角色校验，用 owner 连接串（migrate 服务的
DATABASE_URL）运行；只用于实验实例，不是生产身份管理工具。
DATABASE_URL 取自 compose 的 environment：自带库是 owner，外接库（ADR-0019）是 POSTGRES_MIGRATION_URL 映射来的迁移身份
（库属主），都不经命令行（见 compose-target.sh）。

用法：python change_roles.py <调整清单.json> <输出目录>
调整清单：{"grant": {<主体键>: {<域键>: [角色…]}}, "revoke": {<主体键>: {<域键>: [角色…]}}}，至少有一项；主体与域都
必须已在 ids.json 里，同一个主体、域、角色不能既加又撤。加的角色按 spec 的规则校验（Agent 只持 AGENT，人不持 AGENT，
可带到期时间）；撤只写角色名，ids.json 里这个主体在这个域持有的这个角色，不论到期时间，都撤。撤角色是把 ids.json 记的
那几条指派停用（active=false，valid_to 记为此刻；已经到期的保留原来的 valid_to，打印时标「已到期」），不删，库里留着
历史。按内容幂等：已持有的角色（域、角色、到期时间都相同）不再加，ids.json 里已经没有的角色不再撤，跳过的项都打印
出来；同一个角色换一个到期时间再加，是另一条指派，原来那条照旧生效。有改动时在同一个事务里推进 scope 的 auth_epoch：
与控制面吊销一样锁住 scope 行，和在途的已授权事务串行。ids.json 在提交之前原子替换为调整后的版本（撤掉的指派从列表
里去掉），事务没提交成就换回原来的内容。
"""
from __future__ import annotations

import copy
import importlib.util
import json
import os
from pathlib import Path
import sys


def _load_provision():
    """同目录的 provision.py（容器里两份文件挂在同一个目录下），用它的角色校验。"""
    spec = importlib.util.spec_from_file_location("world_02_provision", Path(__file__).with_name("provision.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


provision = _load_provision()


def plan(ids: dict, changes: object) -> tuple[dict, dict, list[str]]:
    """校验调整清单，返回（要加的角色，要停用的 ids.json 指派行，已是目标状态而跳过的项）；不成立就抛 ValueError，
    列出全部问题。不连库。"""
    if not isinstance(changes, dict) or not changes or set(changes) - {"grant", "revoke"}:
        raise ValueError("调整清单只能有 grant 与 revoke 两项，至少有一项")
    sections = {part: changes.get(part, {}) for part in ("grant", "revoke")}
    problems = []
    for part, section in sections.items():
        if not isinstance(section, dict):
            problems.append(f"{part} 是 {{主体键: {{域键: [角色…]}}}}")
            continue
        for key, roles in section.items():
            if key not in ids["principals"]:
                problems.append(f"{part}：主体 {key!r} 不在 ids.json 里")
            elif not isinstance(roles, dict) or not roles or set(roles) - set(ids["domains"]):
                problems.append(f"{part}：主体 {key!r} 的域必须是 ids.json 里已有的域")
            elif part == "revoke" and any(
                    not isinstance(names, list) or not names or any(name not in provision.WORLD_ROLES for name in names)
                    or len(set(names)) != len(names) for names in roles.values()):
                problems.append(f"revoke：主体 {key!r} 的角色是不重复的 world 角色 {provision.WORLD_ROLES}，不写到期时间")
    if problems:
        raise ValueError("；".join(problems))
    if sections["grant"]:
        # 与供给同一套角色校验：不重复的 world 角色，Agent 只持 AGENT、人不持 AGENT，到期时间带时区、晚于现在。
        provision.check_spec({"tenant_id": ids["tenant_id"], "domains": {key: key for key in ids["domains"]},
                              "principals": {key: {"type": ids["principals"][key]["type"],
                                                   "display_name": ids["principals"][key]["display_name"],
                                                   "roles": roles} for key, roles in sections["grant"].items()}})
    entries = {part: sorted(((key, domain, entry) for key, roles in section.items() for domain, listed in roles.items()
                             for entry in listed), key=lambda item: (item[0], item[1], provision.role_of(item[2])))
               for part, section in sections.items()}
    items = {part: {(key, domain, provision.role_of(entry)) for key, domain, entry in listed}
             for part, listed in entries.items()}
    both = sorted(f"{key} 在 {domain} 的 {role}" for key, domain, role in items["grant"] & items["revoke"])
    if both:
        raise ValueError(f"这些角色既要加又要撤：{both}")
    rows = lambda key, domain, role: [row for row in ids["principals"][key]["assignments"]  # noqa: E731
                                      if (row["domain"], row["role"]) == (domain, role)]
    grants: dict[str, dict[str, list]] = {}
    revokes: dict[str, list[dict]] = {}
    skipped = []
    for key, domain, entry in entries["grant"]:
        if provision.assignment_key(domain, entry) in {provision.assignment_key(row["domain"], row)
                                                      for row in ids["principals"][key]["assignments"]}:
            skipped.append(f"加 {provision.said(key, domain, entry)}：已持有")
        else:
            grants.setdefault(key, {}).setdefault(domain, []).append(entry)
    for key, domain, role in sorted(items["revoke"]):
        if rows(key, domain, role):
            revokes.setdefault(key, []).extend(rows(key, domain, role))
        else:
            skipped.append(f"撤 {key} 在 {domain} 的 {role}：ids.json 里已没有")
    return grants, revokes, skipped


def apply(conn, ids: dict, grants: dict, revokes: dict) -> tuple[dict, set[str]]:
    """在调用方的事务里停用与新建角色指派、推进 auth_epoch，返回（调整后的 ids，撤之前已经到期的指派 id）；不改入参。
    ids.json 指的 scope 与域必须已在这个库里，要撤的每条指派在库里必须还没停用（到期了也算没停用）。"""
    conn.execute("SELECT set_config('app.runtime_write_capability','world-runtime-a1',true)")
    conn.execute("SELECT set_config('app.gov_control_plane','on',true)")
    conn.execute("SELECT set_config('app.governed_scope_id',%s,true)", (ids["scope_id"],))
    # 只核 scope_id：tenant_id 是可改的内部标识（控制面 rename-tenant，A27），ids.json 里可能还是旧名。
    if conn.execute("SELECT 1 FROM gov_scopes WHERE scope_id=%s", (ids["scope_id"],)).fetchone() is None:
        raise ValueError(f"库里没有 ids.json 指的 scope {ids['scope_id']}：连错了库，或输出目录不对")
    present = {str(row[0]) for row in conn.execute("SELECT domain_id FROM gov_domains WHERE scope_id=%s",
                                                    (ids["scope_id"],))}
    missing = sorted(key for key, domain_id in ids["domains"].items() if domain_id not in present)
    if missing:
        raise ValueError(f"库里这个 scope 没有 ids.json 列的域：{missing}")
    # 先锁 scope 行（同控制面吊销），之后的停用与新建都和在途的已授权事务串行。
    conn.execute("UPDATE gov_scopes SET auth_epoch=auth_epoch+1 WHERE scope_id=%s", (ids["scope_id"],))
    updated, expired = copy.deepcopy(ids), set()
    for key, rows in revokes.items():
        principal_id = ids["principals"][key]["principal_id"]
        for row in rows:
            # 已经到期的也停用，但 valid_to 不往后挪（LEAST 忽略 NULL：不到期的记为此刻）；按语句开始的时刻判它
            # 撤之前是否已到期，只用于打印。
            found = conn.execute(
                """UPDATE gov_role_assignments SET active=false, valid_to=LEAST(valid_to, clock_timestamp())
                    WHERE scope_id=%s AND assignment_id=%s AND principal_id=%s AND domain_id=%s AND role=%s AND active
                   RETURNING valid_to < statement_timestamp() AS expired""",
                (ids["scope_id"], row["assignment_id"], principal_id, ids["domains"][row["domain"]],
                 row["role"])).fetchone()
            if found is None:
                raise ValueError(f"库里没有 ids.json 记的这条指派，或已停用：{key} 在 {row['domain']} 的 {row['role']}"
                                 f"（{row['assignment_id']}）；ids.json 与库不一致")
            if found[0]:
                expired.add(row["assignment_id"])
        gone = {row["assignment_id"] for row in rows}
        updated["principals"][key]["assignments"] = [row for row in updated["principals"][key]["assignments"]
                                                     if row["assignment_id"] not in gone]
    for key, roles in grants.items():
        principal = updated["principals"][key]
        for domain_key, entries in roles.items():
            principal["assignments"].extend(
                provision.grant(conn, ids["scope_id"], principal["principal_id"], domain_key,
                                ids["domains"][domain_key], entry) for entry in entries)
    return updated, expired


def main() -> None:
    changes = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    path = Path(sys.argv[2]) / "ids.json"
    before = path.read_text(encoding="utf-8")  # 没有 ids.json 就是还没供给，直接报错
    ids = json.loads(before)
    grants, revokes, skipped = plan(ids, changes)
    expired: set[str] = set()
    if grants or revokes:
        import psycopg  # 只在写库时需要；plan 的测试不连库

        staged, replaced = path.with_name("ids.json.tmp"), False
        try:
            with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
                updated, expired = apply(conn, ids, grants, revokes)
                # 在提交之前原子替换：替换不成就整个回滚；提交不成就换回原来的内容。
                staged.write_text(json.dumps(updated, ensure_ascii=False, indent=1), encoding="utf-8")
                os.replace(staged, path)
                replaced = True
        except BaseException:
            if replaced:
                path.write_text(before, encoding="utf-8")
            staged.unlink(missing_ok=True)
            raise
    print(json.dumps({"scope_id": ids["scope_id"], "granted": grants,
                      "revoked": {key: [f"{row['domain']} {row['role']}"
                                        + ("（已到期）" if row["assignment_id"] in expired else "") for row in rows]
                                  for key, rows in revokes.items()},
                      "skipped": skipped}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
