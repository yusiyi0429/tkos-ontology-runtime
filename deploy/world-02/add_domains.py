"""world-02：往已经供给过的 scope 里追加域，并给已有主体加上新域里的角色。

provision.py 只在建 scope 时建域；add_principals.py 只往已有的域里加新主体，不改已有主体。0.2 里一个域只能有一个
责任单元，已在运行的 scope 要多一个能力域或战场，就先用这里建域、给已有主体（CEO、天枢等）加新域里的角色，并为库里
还没有激活策略的域生成策略文件；add-domains.sh 接着用 tkos-governed-control install-activation-policy 装。新域里的
新主体之后照旧用 add-principals.sh 加。与 provision.py 同一种合成控制面写法、同一套角色校验，用 owner 连接串
（migrate 服务的 DATABASE_URL）运行；只用于实验实例，不是生产身份管理工具。
DATABASE_URL 取自 compose 的 environment：自带库是 owner，外接库（ADR-0019）是 POSTGRES_MIGRATION_URL 映射来的迁移身份
（库属主），都不经命令行（见 compose-target.sh）。

用法：python add_domains.py <追加清单.json> <输出目录>
追加清单：{"domains": {<域键>: <域名>}, "grants": {<已有主体键>: {<域键>: [角色…]}}}，grants 可省。grants 只能落在
这份清单列的域上（已有域里改角色不在这里做），角色规则同 spec（Agent 只持 AGENT，人不持 AGENT，可带到期时间）。按键
幂等：ids.json 里已有的域键跳过，但库里的域名必须与清单一致、清单给它的角色（含到期时间）必须都已在 ids.json 里，
否则整份拒绝；其余的域与角色在一个事务里建。ids.json 在提交之前原子替换为追加后的版本，事务没提交成就换回原来的内容。
提交之后另写到输出目录（也是先写临时文件再换名）：库里还没有激活策略的每个域一份 activation-<域id>.json，以及
activation-pending.txt（每行一个域 id）。

策略按 scope 现在的默认契约生成：同一事务里读库里 scope 级创建策略的默认契约（provision.scope_version；升级过的 scope
是 0.3，ids.json 记的仍是供给时的版本，不改它）。0.2 的同以前；0.3 的就是 upgrade-world 给各域装的那一版
（provision.domain_activation），写明 contract_version。scope 还没装策略时按 ids.json 记的版本；别的版本整份拒绝。
"""
from __future__ import annotations

import copy
import importlib.util
import json
import os
from pathlib import Path
import sys
import uuid


def _load_provision():
    """同目录的 provision.py（容器里两份文件挂在同一个目录下），用它的校验与激活策略。"""
    spec = importlib.util.spec_from_file_location("world_02_provision", Path(__file__).with_name("provision.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


provision = _load_provision()


def plan(ids: dict, additions: object) -> tuple[dict, dict, list[str]]:
    """校验追加清单，返回（要新建的域，要加的角色，已存在而跳过的域键）；不成立就抛 ValueError，列出全部问题。不连库。
    已存在的域，名称要等连库时才核（ids.json 不记域名）。"""
    if not isinstance(additions, dict) or "domains" not in additions or set(additions) - {"domains", "grants"}:
        raise ValueError("追加清单只能有 domains 与 grants 两项，domains 必须有")
    domains, grants = additions["domains"], additions.get("grants", {})
    if not isinstance(domains, dict) or not domains:
        raise ValueError("domains 不能为空")
    if not isinstance(grants, dict):
        raise ValueError("grants 是 {主体键: {域键: [角色…]}}")
    problems = [f"域 {key!r}：键为小写字母、数字与连字符，名称非空" for key, name in domains.items()
                if not provision.KEY.match(key) or not isinstance(name, str) or not name.strip()]
    for key, roles in grants.items():
        if key not in ids["principals"]:
            problems.append(f"主体 {key!r} 不在 ids.json 里：新主体用 add-principals.sh 加")
        elif not isinstance(roles, dict) or set(roles) - set(domains):
            problems.append(f"主体 {key!r}：grants 只能落在这份清单列的域上（已有域里改角色不在这里做）")
    if problems:
        raise ValueError("；".join(problems))
    if grants:
        # 与供给同一套角色校验：不重复的 world 角色，Agent 只持 AGENT、人不持 AGENT。
        provision.check_spec({"tenant_id": ids["tenant_id"], "domains": {"company": "company", **domains},
                              "principals": {key: {"type": ids["principals"][key]["type"],
                                                   "display_name": ids["principals"][key]["display_name"],
                                                   "roles": roles} for key, roles in grants.items()}})
    skipped = [key for key in domains if key in ids["domains"]]
    held = lambda key: {provision.assignment_key(row["domain"], row)  # noqa: E731
                        for row in ids["principals"][key]["assignments"]}
    missing = sorted(provision.said(key, domain, entry) for key, roles in grants.items() for domain in skipped
                     for entry in roles.get(domain, []) if provision.assignment_key(domain, entry) not in held(key))
    if missing:
        raise ValueError(f"这些域已在 ids.json 里，清单给的角色却没有：{missing}；已有域里改角色不在这里做")
    new_domains = {key: name for key, name in domains.items() if key not in ids["domains"]}
    new_grants = {key: {domain: names for domain, names in roles.items() if domain in new_domains}
                  for key, roles in grants.items()}
    return new_domains, {key: roles for key, roles in new_grants.items() if roles}, skipped


def add(conn, ids: dict, listed: dict, new_domains: dict, new_grants: dict) -> tuple[dict, list[str], str]:
    """在调用方的事务里建域与角色指派，返回（追加后的 ids，库里还没有激活策略的域 id，scope 现在的默认契约）；不改
    入参。ids.json 指的 scope 与域必须已在这个库里，清单里已存在的域名称必须与库里一致；默认契约只认 0.2 与 0.3。"""
    conn.execute("SELECT set_config('app.runtime_write_capability','tkos-runtime-a1',true)")
    conn.execute("SELECT set_config('app.gov_control_plane','on',true)")
    conn.execute("SELECT set_config('app.governed_scope_id',%s,true)", (ids["scope_id"],))
    # 只核 scope_id：tenant_id 是可改的内部标识（控制面 rename-tenant，A27），ids.json 里可能还是旧名。
    if conn.execute("SELECT 1 FROM gov_scopes WHERE scope_id=%s", (ids["scope_id"],)).fetchone() is None:
        raise ValueError(f"库里没有 ids.json 指的 scope {ids['scope_id']}：连错了库，或输出目录不对")
    version = provision.scope_version(conn, ids["scope_id"]) or ids.get("contract_version", provision.V02)
    if version not in provision.CONTRACTS:
        raise ValueError(f"这个 scope 的默认契约是 {version}：只给 {'、'.join(provision.CONTRACTS)} 的 scope 加域")
    present = {str(row[0]): row[1] for row in conn.execute("SELECT domain_id, name FROM gov_domains WHERE scope_id=%s",
                                                            (ids["scope_id"],))}
    missing = sorted(key for key, domain_id in ids["domains"].items() if domain_id not in present)
    if missing:
        raise ValueError(f"库里这个 scope 没有 ids.json 列的域：{missing}")
    renamed = sorted(key for key, name in listed.items()
                     if key in ids["domains"] and present[ids["domains"][key]] != name)
    if renamed:
        raise ValueError(f"这些域已在 ids.json 里、库里的名称与清单不同：{renamed}；改已有的域不在这里做")
    updated = copy.deepcopy(ids)
    for key, name in new_domains.items():
        domain_id = str(uuid.uuid4())
        conn.execute("INSERT INTO gov_domains(domain_id,scope_id,name) VALUES (%s,%s,%s)",
                     (domain_id, ids["scope_id"], name))
        updated["domains"][key] = domain_id
    for key, roles in new_grants.items():
        principal = updated["principals"][key]
        for domain_key, entries in roles.items():
            principal["assignments"].extend(
                provision.grant(conn, ids["scope_id"], principal["principal_id"], domain_key,
                                updated["domains"][domain_key], entry) for entry in entries)
    installed = {str(row[0]) for row in conn.execute(
        "SELECT DISTINCT domain_id FROM gov_activation_policies WHERE scope_id=%s", (ids["scope_id"],))}
    return updated, [domain_id for domain_id in updated["domains"].values() if domain_id not in installed], version


def _replace(path: Path, text: str) -> None:
    """先写同目录的临时文件再换名，不原地覆盖：输出目录跑完会 chown 回部署用户，上一次留下的文件一次性容器
    （uid 10001）写不进去，换名与删除只要目录可写。上一次中断留下的临时文件先删掉。不用 tempfile：它建的是 0600，
    add-domains.sh 在主机上以部署用户读待装清单时文件还属 10001。"""
    staged = path.with_name(path.name + ".tmp")
    staged.unlink(missing_ok=True)
    staged.write_text(text, encoding="utf-8")
    os.replace(staged, path)


def main() -> None:
    additions = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    out = Path(sys.argv[2])
    path = out / "ids.json"
    before = path.read_text(encoding="utf-8")  # 没有 ids.json 就是还没供给，直接报错
    ids = json.loads(before)
    new_domains, new_grants, skipped = plan(ids, additions)

    import psycopg  # 只在写库时需要；plan 的测试不连库

    staged, replaced = path.with_name("ids.json.tmp"), False
    try:
        with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
            updated, pending, version = add(conn, ids, additions["domains"], new_domains, new_grants)
            if updated != ids:
                # 在提交之前原子替换：替换不成就整个回滚；提交不成就换回原来的内容。
                staged.write_text(json.dumps(updated, ensure_ascii=False, indent=1), encoding="utf-8")
                os.replace(staged, path)
                replaced = True
    except BaseException:
        if replaced:
            path.write_text(before, encoding="utf-8")
        staged.unlink(missing_ok=True)
        raise
    # 策略文件在提交之后写：写不成就重跑，已建的域跳过，没装策略的域照样列出来，上一次留下的文件照样换掉。
    keys = {domain_id: key for key, domain_id in updated["domains"].items()}
    for domain_id in pending:
        policy = provision.domain_activation(version, keys[domain_id])
        _replace(out / f"activation-{domain_id}.json", json.dumps(policy, ensure_ascii=False, indent=1))
    _replace(out / "activation-pending.txt", "".join(f"{domain_id}\n" for domain_id in pending))
    print(json.dumps({"scope_id": ids["scope_id"], "contract_version": version,
                      "added": {key: updated["domains"][key] for key in new_domains},
                      "granted": new_grants, "skipped": skipped, "activation_pending": pending},
                     ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
