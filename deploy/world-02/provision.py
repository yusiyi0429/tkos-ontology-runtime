"""world-02 实验实例的供给：按 spec 建 scope、域、主体与角色指派，并生成控制面装 tkos.world 要用的策略文件。

用 owner 连接串（migrate 服务的 DATABASE_URL）运行，和验收夹具、实验播种一样的合成控制面写法；只用于实验实例，
不是生产身份管理工具。凭证不在这里签，用 tkos-governed-control issue-credential。
DATABASE_URL 取自 compose 的 environment：自带库是 owner，外接库（ADR-0019）是 POSTGRES_MIGRATION_URL 映射来的迁移身份
（库属主），都不经命令行（见 compose-target.sh）。

用法：python provision.py <spec.json> <输出目录> [--contract-version tkos.world/0.3]
--contract-version 是 scope 的默认契约，默认 tkos.world/0.2；给 tkos.world/0.3 就直接按 0.3 供给，策略与原地升级
（tkos-governed-control upgrade-world）装的一致（契约 0.3 第 1.1 节）。
输出：ids.json（scope、域、主体 id；contract_version 记供给时的版本）、scope-policy.json（默认契约就是这个版本，钉
同版本的 profile）、每个域一份 activation-<域id>.json：
  - 0.2 与 0.2 验收一致：只开支持登记里已实现的动作，门动作按登记的门表，其余对全部 world 角色开放，谁能做什么由
    服务代码的责任人规则拦下；
  - 0.3 就是升级命令给各域装的那一版（world_v03_upgrade.activation_policy：同一规则按 0.3 的支持登记与登记，写明
    contract_version），只有 notes 写域键。
输出目录里已有 ids.json 就什么都不做：重跑会建出第二个 scope。

scope 之后被 upgrade-world 升到 0.3，ids.json 与输出目录里的策略文件都不变，记的还是供给时的版本；scope 现在的默认
契约以库里 scope 级创建策略为准（scope_version，add_domains.py 按它给新域生成策略）。

角色条目是角色名，或 {"role": 角色名, "valid_to": 到期时间}：到期时间是带时区的 ISO 8601、晚于现在，写进这条指派的
valid_to，到期后服务端判权与「谁负责」都不再算它，不用手动撤；ids.json 里这一行也记下 valid_to。不写就不到期。

主体可另写 "read_only": true：给它签只读凭证（#161，要服务端支持只读凭证），能读、能取上下文，提交、prepare、
证据上传一律 403。ids.json 里这个主体也记下 read_only，provision-and-install.sh 签发时据此加 --read-only。
另可写 issued_to（接收方角色／接入维护方）、purpose（用途），签发时带进控制面审计；不写就保持未知。
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import uuid

# 角色表与「Agent 只持 AGENT，人不持 AGENT」只在结构核心一处（ADR-0022 决定三）。
from memory_service_runtime.governed.world_structure_models import WORLD_ROLES, role_fits

DOCS = Path("/opt/tkos/docs")
V02, V03 = "tkos.world/0.2", "tkos.world/0.3"
CONTRACTS = (V02, V03)
# profile 的（结构版本，契约修订）-> 它属于的契约版本
PROFILES = {("tkos.world-profile/0.2", "0.2"): V02, ("tkos.world-profile/0.3", "0.3"): V03}
KEY = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")  # 主体键也是凭证文件名 out/<键>.token


def role_of(entry: object) -> object:
    """角色条目里的角色名：条目是角色名，或 {"role": 角色名, "valid_to": 到期时间}。"""
    return entry.get("role") if isinstance(entry, dict) else entry


def valid_to_of(entry: object) -> str | None:
    """角色条目或 ids.json 指派行的到期时间原文；没写就是 None（不到期）。"""
    return entry.get("valid_to") if isinstance(entry, dict) else None


def until(text: str | None) -> str | None:
    """到期时间的比较形式（UTC）：按内容幂等时，同一时刻的不同写法算同一个到期时间。"""
    return None if text is None else datetime.fromisoformat(text).astimezone(timezone.utc).isoformat()


def assignment_key(domain: str, entry: object) -> tuple[str, object, str | None]:
    """一条指派的内容：域、角色、到期时间。主体、域、角色相同而到期时间不同，算两条指派。"""
    return domain, role_of(entry), until(valid_to_of(entry))


def _expiry_problem(entry: object, now: datetime) -> str | None:
    """角色条目的形状与到期时间不成立时，返回问题；成立返回 None。"""
    if not isinstance(entry, dict):
        return None
    if set(entry) != {"role", "valid_to"}:
        return "带到期时间的角色写成 {\"role\": 角色名, \"valid_to\": 到期时间}"
    try:
        valid_to = datetime.fromisoformat(entry["valid_to"])
    except (TypeError, ValueError):
        return f"到期时间 {entry['valid_to']!r} 不是 ISO 8601"
    if valid_to.utcoffset() is None:
        return f"到期时间 {entry['valid_to']!r} 要带时区"
    if valid_to <= now:
        return f"到期时间 {entry['valid_to']!r} 要晚于现在"
    return None


def grant(conn, scope_id: str, principal_id: str, domain_key: str, domain_id: str, entry: object) -> dict:
    """在调用方的事务里建一条角色指派，返回 ids.json 里记的那一行；条目带到期时间就写进 valid_to。"""
    assignment_id, role, valid_to = str(uuid.uuid4()), role_of(entry), valid_to_of(entry)
    conn.execute("INSERT INTO gov_role_assignments(assignment_id,scope_id,principal_id,domain_id,role,valid_to)"
                 " VALUES (%s,%s,%s,%s,%s,%s)",
                 (assignment_id, scope_id, principal_id, domain_id, role,
                  None if valid_to is None else datetime.fromisoformat(valid_to)))
    row = {"domain": domain_key, "role": role, "assignment_id": assignment_id}
    return row if valid_to is None else row | {"valid_to": valid_to}


def said(key: str, domain: str, entry: object) -> str:
    """打印用：某主体在某域的一条角色，带到期时间就写上。"""
    valid_to = valid_to_of(entry)
    return f"{key} 在 {domain} 的 {role_of(entry)}" + ("" if valid_to is None else f"（到期 {valid_to}）")


def expiring(principals: dict) -> dict[str, list[str]]:
    """ids.json 里带到期时间的指派，按主体列出，打印给执行的人看；没有就是空。"""
    found = {key: [f"{row['domain']} {row['role']} 到期 {row['valid_to']}" for row in principal["assignments"]
                   if valid_to_of(row) is not None] for key, principal in principals.items()}
    return {key: rows for key, rows in found.items() if rows}


def check_spec(spec: object, now: datetime | None = None) -> None:
    """spec 不成立就抛 ValueError，列出全部问题；什么都没写库之前调用。now 只给测试用，默认此刻。"""
    now = now or datetime.now(timezone.utc)
    problems = []
    if not isinstance(spec, dict) or set(spec) - {"tenant_id", "domains", "principals", "notes"}:
        raise ValueError("spec 只能有 tenant_id、domains、principals、notes 四项")
    if not isinstance(spec.get("tenant_id"), str) or not spec["tenant_id"].strip():
        problems.append("tenant_id 必须是非空文本")
    domains = spec.get("domains")
    if not isinstance(domains, dict) or "company" not in domains:
        problems.append("domains 必须含公司域 company")
        domains = domains if isinstance(domains, dict) else {}
    for key, name in domains.items():
        if not KEY.match(key) or not isinstance(name, str) or not name.strip():
            problems.append(f"域 {key!r}：键为小写字母、数字与连字符，名称非空")
    principals = spec.get("principals")
    if not isinstance(principals, dict) or not principals:
        problems.append("principals 不能为空")
        principals = {}
    for key, principal in principals.items():
        where = f"主体 {key!r}"
        if not KEY.match(key):
            problems.append(f"{where}：键为小写字母、数字与连字符（它也是凭证文件名）")
        if (not isinstance(principal, dict)
                or set(principal) - {"read_only", "issued_to", "purpose"} != {"type", "display_name", "roles"}):
            problems.append(f"{where}：只能且必须有 type、display_name、roles，另可写 read_only、issued_to、purpose")
            continue
        for name, limit in (("issued_to", 200), ("purpose", 500)):
            if name in principal and (not isinstance(principal[name], str) or principal[name] != principal[name].strip()
                                      or not 1 <= len(principal[name]) <= limit):
                problems.append(f"{where}：{name} 是 1–{limit} 字的非空文本，首尾不留空白")
        if not isinstance(principal.get("read_only", False), bool):
            problems.append(f"{where}：read_only 是 true 或 false（true 就签只读凭证）")
        if principal["type"] not in ("human", "agent"):
            problems.append(f"{where}：type 是 human 或 agent")
        if not isinstance(principal["display_name"], str) or not principal["display_name"].strip():
            problems.append(f"{where}：display_name 非空")
        roles = principal["roles"]
        if not isinstance(roles, dict) or not roles:
            problems.append(f"{where}：roles 至少在一个域有角色")
            continue
        for domain, entries in roles.items():
            if domain not in domains:
                problems.append(f"{where}：域 {domain!r} 不在 domains 里")
            entries = entries if isinstance(entries, list) else []
            problems.extend(f"{where} 在 {domain!r}：{problem}" for entry in entries
                            if (problem := _expiry_problem(entry, now)))
            names = [role_of(entry) for entry in entries]
            if (not names or any(not isinstance(name, str) or name not in WORLD_ROLES for name in names)
                    or len(set(names)) != len(names)):
                problems.append(f"{where} 在 {domain!r}：角色是不重复的 world 角色 {WORLD_ROLES}")
            elif not all(role_fits(principal["type"], name) for name in names):
                problems.append(f"{where} 在 {domain!r}：Agent 只持 AGENT，人不持 AGENT")
    if problems:
        raise ValueError("；".join(problems))


def principal_row(principal_id: str, principal: dict, assignments: list[dict]) -> dict:
    """ids.json 里一个主体的行；要只读凭证的另记 read_only，签发那一步按它加 --read-only。"""
    row = {"principal_id": principal_id, "type": principal["type"], "display_name": principal["display_name"],
           "assignments": assignments}
    if principal.get("read_only"):
        row["read_only"] = True
    row.update({key: principal[key] for key in ("issued_to", "purpose") if key in principal})
    return row


def activation_policy(registry: dict, support: dict, note: str) -> dict:
    """0.2 验收（acceptance/world_v02/fixture.py 的 action_roles）同一规则：支持登记里已实现的动作，门动作取登记的
    门表（ADR-0005），其余对全部 world 角色开放。"""
    implemented = set(support["actions"])
    action_roles = {a["action"]: list(a["gate_roles"] or WORLD_ROLES)
                    for a in registry["actions"] if a["action"] in implemented}
    if set(action_roles) != implemented:
        raise ValueError(f"支持登记里有登记没有的动作：{sorted(implemented - set(action_roles))}")
    return {"action_roles": action_roles, "notes": note}


def domain_activation(contract: str, key: str) -> dict:
    """域 key 的激活策略，notes 写域键。0.2 按 DOCS 里 0.2 的登记与支持登记生成（activation_policy，内容同以前）；0.3
    就是升级命令给各域装的那一版（world_v03_upgrade.activation_policy，写明 contract_version），不另抄规则，只换 notes。
    0.3 的模块在用到时才导入：0.2 的供给不要求镜像带 0.3。"""
    note = (f"world-02 {key}：{contract.removeprefix('tkos.world/')} 已实现的动作，门动作按登记门表，"
            "其余对全部 world 角色开放")
    if contract == V03:
        from memory_service_runtime.governed import world_v03_upgrade
        return {**world_v03_upgrade.activation_policy(), "notes": note}
    load = lambda name: json.loads((DOCS / name).read_text(encoding="utf-8"))  # noqa: E731
    return activation_policy(load("contracts/world-registry-0.2.json"), load("runtime-world-support-0.2.json"), note)


def scope_policy(profile: dict, notes: str) -> dict:
    """scope 默认策略：默认协议 tkos.world，默认契约是 profile 所属的版本（0.2 或 0.3），钉这个 profile。0.3 的与升级命令
    换上的创建策略（world_v03_upgrade.creation_policy）除 notes 外相同。"""
    version = PROFILES.get((profile.get("profile_core_schema_version"), profile["action_contract_ref"].get("revision")))
    if version is None:
        raise ValueError("profile 不是 tkos.world 0.2 或 0.3 的 profile")
    return {"default_protocol": "tkos.world", "default_contract_version": version,
            "allow_legacy_create": False, "record_origin": "synthetic",
            "default_profile_ref": {"profile_id": profile["profile_id"], "revision": profile["revision"]},
            "experimental": True, "notes": notes}


def scope_version(conn, scope_id: str) -> str | None:
    """scope 现在的默认契约版本：scope 级创建策略最新一条的 default_contract_version（取法同 protocol.creation_policy；
    world-02 的域不装域级创建策略，新域就按它）。还没装策略就是 None。upgrade-world 改的是库里的策略，不改 ids.json，
    所以升级过的 scope 以这里为准。调用者已在这个 scope 的控制面事务里。"""
    row = conn.execute("SELECT content->>'default_contract_version' FROM gov_protocol_policies"
                       " WHERE scope_id=%s AND domain_id IS NULL"
                       " ORDER BY policy_seq DESC, recorded_at DESC, policy_row_id DESC LIMIT 1",
                       (scope_id,)).fetchone()
    return None if row is None else row[0]


def main() -> None:
    parser = argparse.ArgumentParser(description="按 spec 供给一个 world-02 的 scope（见文件头）")
    parser.add_argument("spec", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--contract-version", choices=CONTRACTS, default=V02,
                        help="scope 的默认契约；默认 tkos.world/0.2，tkos.world/0.3 直接按 0.3 供给")
    args = parser.parse_args()
    spec, out, contract = json.loads(args.spec.read_text(encoding="utf-8")), args.out, args.contract_version
    if (out / "ids.json").exists():
        print(f"{out / 'ids.json'} 已存在，跳过供给（删掉输出目录再跑会在同一个库里建出第二个 scope；"
              "重建要换空库：自带库是 compose down -v，外接库由数据库负责人另建）")
        return
    check_spec(spec)
    profile = json.loads((DOCS / f"contracts/world-profile-{contract.removeprefix('tkos.world/')}.json")
                         .read_text(encoding="utf-8"))
    policy = scope_policy(profile, spec.get("notes", "world-02"))
    ids = {"scope_id": str(uuid.uuid4()), "tenant_id": spec["tenant_id"], "company_id": str(uuid.uuid4()),
           "contract_version": contract,
           "domains": {key: str(uuid.uuid4()) for key in spec["domains"]}, "principals": {}}
    activation = {key: domain_activation(contract, key) for key in spec["domains"]}

    import psycopg  # 只在写库时需要；纯逻辑（上面三个函数）的测试不连库

    out.mkdir(parents=True, exist_ok=True)
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        conn.execute("SELECT set_config('app.runtime_write_capability','tkos-runtime-a1',true)")
        conn.execute("SELECT set_config('app.gov_control_plane','on',true)")
        conn.execute("SELECT set_config('app.governed_scope_id',%s,true)", (ids["scope_id"],))
        conn.execute("INSERT INTO gov_scopes(scope_id,tenant_id,company_id) VALUES (%s,%s,%s)",
                     (ids["scope_id"], ids["tenant_id"], ids["company_id"]))
        for key, name in spec["domains"].items():
            conn.execute("INSERT INTO gov_domains(domain_id,scope_id,name) VALUES (%s,%s,%s)",
                         (ids["domains"][key], ids["scope_id"], name))
        for key, principal in spec["principals"].items():
            principal_id = str(uuid.uuid4())
            conn.execute("INSERT INTO gov_principals(principal_id,scope_id,principal_type,display_name) VALUES (%s,%s,%s,%s)",
                         (principal_id, ids["scope_id"], principal["type"], principal["display_name"]))
            assignments = [grant(conn, ids["scope_id"], principal_id, domain_key, ids["domains"][domain_key], entry)
                           for domain_key, entries in principal["roles"].items() for entry in entries]
            ids["principals"][key] = principal_row(principal_id, principal, assignments)
        # 文件在提交之前写：写不成就整个回滚，不留下没有 ids.json 的 scope。
        for key, domain_id in ids["domains"].items():
            (out / f"activation-{domain_id}.json").write_text(
                json.dumps(activation[key], ensure_ascii=False, indent=1), encoding="utf-8")
        (out / "scope-policy.json").write_text(json.dumps(policy, ensure_ascii=False, indent=1), encoding="utf-8")
        (out / "ids.json").write_text(json.dumps(ids, ensure_ascii=False, indent=1), encoding="utf-8")
    summary = {"scope_id": ids["scope_id"], "domains": ids["domains"],
               "principals": {k: v["principal_id"] for k, v in ids["principals"].items()}}
    if found := expiring(ids["principals"]):
        summary["expiring"] = found
    print(json.dumps(summary, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
