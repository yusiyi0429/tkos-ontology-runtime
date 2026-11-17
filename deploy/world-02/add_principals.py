"""world-02：往已经供给过的 scope 里追加主体与角色指派。

provision.py 只在建 scope 时供给一次（输出目录里已有 ids.json 就跳过），控制面 tkos-governed-control 只给已有主体
签发、轮换、吊销凭证；给已在运行的 scope 加人（例如给某人的 Codex 建一个 Agent 身份）用这里。与 provision.py
同一种合成控制面写法、同一套主体校验，用 owner 连接串（migrate 服务的 DATABASE_URL）运行；只用于实验实例，
不是生产身份管理工具。凭证不在这里签，由 add-principals.sh 接着用 tkos-governed-control issue-credential 签。
DATABASE_URL 取自 compose 的 environment：自带库是 owner，外接库（ADR-0019）是 POSTGRES_MIGRATION_URL 映射来的迁移身份
（库属主），都不经命令行（见 compose-target.sh）。

用法：python add_principals.py <追加清单.json> <输出目录>
追加清单：{"principals": {<键>: {"type", "display_name", "roles": {<域键>: [角色…]}}}}，主体的写法同 spec（角色
可带到期时间，主体可写 read_only 要只读凭证），域键必须是 ids.json 里已有的域。按键幂等：ids.json 里已有的键，类型、
显示名、角色（含到期时间）与 read_only 都一致就跳过，不一致就整份拒绝（改已有主体不在这里做）；其余的键在一个事务里建主体与角色指派。ids.json 在提交之前
原子替换为追加后的版本，事务没提交成就换回原来的内容。
"""
from __future__ import annotations

from collections import Counter
import copy
import importlib.util
import json
import os
from pathlib import Path
import sys
import uuid


def _load_provision():
    """同目录的 provision.py（容器里两份文件挂在同一个目录下），用它的 check_spec。"""
    spec = importlib.util.spec_from_file_location("world_02_provision", Path(__file__).with_name("provision.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


provision = _load_provision()


def _held(principal: dict) -> Counter:
    """ids.json 里一个主体的指派内容（域、角色、到期时间）。"""
    return Counter(provision.assignment_key(row["domain"], row) for row in principal["assignments"])


def _wanted(roles: dict) -> Counter:
    """追加清单里一个主体的指派内容（域、角色、到期时间）。"""
    return Counter(provision.assignment_key(domain, entry) for domain, entries in roles.items() for entry in entries)


def plan(ids: dict, additions: object) -> tuple[dict, list[str]]:
    """校验追加清单，返回（要新建的主体，已存在而跳过的键）；不成立就抛 ValueError，列出全部问题。不连库。"""
    if not isinstance(additions, dict) or set(additions) != {"principals"}:
        raise ValueError("追加清单只能且必须有 principals 一项")
    # 与供给同一套校验：键、类型、显示名、角色，Agent 只持 AGENT、人不持 AGENT；域必须是这个 scope 已有的域。
    provision.check_spec({"tenant_id": ids["tenant_id"], "domains": {key: key for key in ids["domains"]},
                          "principals": additions["principals"]})
    new, skipped, conflicts = {}, [], []
    for key, principal in additions["principals"].items():
        existing = ids["principals"].get(key)
        if existing is None:
            new[key] = principal
        elif ((existing["type"], existing["display_name"], _held(existing), bool(existing.get("read_only")),
               existing.get("issued_to"), existing.get("purpose"))
              == (principal["type"], principal["display_name"], _wanted(principal["roles"]),
                  bool(principal.get("read_only")), principal.get("issued_to"), principal.get("purpose"))):
            skipped.append(key)
        else:
            conflicts.append(key)
    if conflicts:
        raise ValueError(f"这些键已在 ids.json 里、内容不同：{conflicts}；改已有主体不在这里做")
    return new, skipped


def add(conn, ids: dict, new: dict) -> dict:
    """在调用方的事务里建主体与角色指派，返回追加后的 ids（不改入参）。ids.json 指的 scope 与域必须已在这个库里。"""
    conn.execute("SELECT set_config('app.runtime_write_capability','tkos-runtime-a1',true)")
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
    updated = copy.deepcopy(ids)
    for key, principal in new.items():
        principal_id = str(uuid.uuid4())
        conn.execute("INSERT INTO gov_principals(principal_id,scope_id,principal_type,display_name) VALUES (%s,%s,%s,%s)",
                     (principal_id, ids["scope_id"], principal["type"], principal["display_name"]))
        assignments = [provision.grant(conn, ids["scope_id"], principal_id, domain_key, ids["domains"][domain_key],
                                       entry) for domain_key, entries in principal["roles"].items() for entry in entries]
        updated["principals"][key] = provision.principal_row(principal_id, principal, assignments)
    return updated


def main() -> None:
    additions = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    path = Path(sys.argv[2]) / "ids.json"
    before = path.read_text(encoding="utf-8")  # 没有 ids.json 就是还没供给，直接报错
    ids = json.loads(before)
    new, skipped = plan(ids, additions)
    updated = ids
    if new:
        import psycopg  # 只在写库时需要；plan 的测试不连库

        staged, replaced = path.with_name("ids.json.tmp"), False
        try:
            with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
                updated = add(conn, ids, new)
                # 在提交之前原子替换：替换不成就整个回滚；提交不成就换回原来的内容。
                staged.write_text(json.dumps(updated, ensure_ascii=False, indent=1), encoding="utf-8")
                os.replace(staged, path)
                replaced = True
        except BaseException:
            if replaced:
                path.write_text(before, encoding="utf-8")
            staged.unlink(missing_ok=True)
            raise
    summary = {"scope_id": ids["scope_id"], "added": {key: updated["principals"][key]["principal_id"] for key in new},
               "skipped": skipped}
    if found := provision.expiring({key: updated["principals"][key] for key in new}):
        summary["expiring"] = found
    print(json.dumps(summary, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
