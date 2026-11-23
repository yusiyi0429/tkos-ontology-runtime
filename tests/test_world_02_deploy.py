"""deploy/world-02 的纯逻辑：spec 校验、0.2 与 0.3 策略生成、冒烟认 scope 的版本、env 模板与构建脚本的 wheel 规则。
不连库、不起容器。"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "deploy" / "world-02"


def load(name: str):
    spec = importlib.util.spec_from_file_location(f"world_02_{name}", DEPLOY / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


provision, smoke, build = load("provision"), load("smoke"), load("build_images")
# 外接版固定目录的 .env 里放的合成口令：外接写法下 shell 不读 .env，它不该出现在任何 docker 命令行或环境里。
SENTINEL = "synthetic-sentinel-password"
EXAMPLE = json.loads((DEPLOY / "spec.example.json").read_text(encoding="utf-8"))
EO_EXAMPLE = json.loads((DEPLOY / "spec.eo.example.json").read_text(encoding="utf-8"))
REGISTRY = json.loads((ROOT / "docs/contracts/world-registry-0.2.json").read_text(encoding="utf-8"))
SUPPORT = json.loads((ROOT / "docs/runtime-world-support-0.2.json").read_text(encoding="utf-8"))


def test_the_example_spec_is_valid_and_carries_what_the_smoke_uses() -> None:
    provision.check_spec(EXAMPLE)
    assert set(smoke.KEYS) == set(EXAMPLE["principals"]) and set(smoke.DOMAINS) == set(EXAMPLE["domains"])
    agents = {key for key, p in EXAMPLE["principals"].items() if p["type"] == "agent"}
    assert agents == {"tianshu", "eo-coagent", "exec-agent"}
    assert set(EXAMPLE["principals"]["tianshu"]["roles"]) == set(EXAMPLE["domains"])


def test_the_experiment_scope_roster_is_the_company_and_eo_with_placeholder_names() -> None:
    provision.check_spec(EO_EXAMPLE)
    assert set(EO_EXAMPLE["domains"]) == {"company", "eo"}
    assert {key: p["roles"] for key, p in EO_EXAMPLE["principals"].items()} == {
        "ceo": {"company": ["CEO"], "eo": ["CEO"]}, "eo-dri": {"eo": ["DOMAIN_DRI", "OWNER", "IC"]},
        "eo-owner": {"eo": ["OWNER", "IC"]}, "tianshu": {"company": ["AGENT"], "eo": ["AGENT"]},
        "eo-coagent": {"eo": ["AGENT"]}, "exec-agent": {"eo": ["AGENT"]}}
    humans = {key: p["display_name"] for key, p in EO_EXAMPLE["principals"].items() if p["type"] == "human"}
    assert humans == {"ceo": "CEO", "eo-dri": "E&O DRI", "eo-owner": "E&O Mission Owner"}  # 真名只在主机上填


def test_issuance_metadata_survives_the_manifest_round_trip() -> None:
    spec = deepcopy(EXAMPLE)
    metadata = {"issued_to": "E&O 接入维护方", "purpose": "Synthetic context reads"}
    principal = spec["principals"]["tianshu"]
    principal.update(metadata)
    provision.check_spec(spec)
    row = provision.principal_row("synthetic-id", principal, [])
    assert {key: row[key] for key in metadata} == metadata


@pytest.mark.parametrize(("key", "value"), [("issued_to", ""), ("issued_to", "x" * 201),
    ("purpose", "x" * 501), ("purpose", " not trimmed"), ("purpose", None)])
def test_invalid_issuance_metadata_is_refused_before_provisioning(key, value) -> None:
    spec = deepcopy(EXAMPLE)
    spec["principals"]["tianshu"][key] = value
    with pytest.raises(ValueError, match=key):
        provision.check_spec(spec)


def clean_env() -> dict[str, str]:
    """跑运维脚本用的环境：去掉会改变脚本走哪条路的变量，免得开发机上恰好设了它们。"""
    unset = {"CONTRACT_VERSION", "APP", "LAB", "OUT", "SPEC", "ADD", "CHANGE", "PROJECT", "POSTGRES_UP",
             "DATABASE_URL", "MIGRATION_DATABASE_URL"}
    return {key: value for key, value in os.environ.items() if key not in unset}


def external_app(tmp_path) -> Path:
    """外接版的固定部署目录（compose.yaml 与 .env）；假 docker 不读它们，只核脚本在这里执行、把它们写全在参数里。"""
    app = tmp_path / "app"
    app.mkdir()
    (app / "compose.yaml").write_text("services: {}\n")
    (app / ".env").write_text(f"POSTGRES_MIGRATION_URL=postgresql://m:{SENTINEL}@10.0.0.1:5432/w\n")
    return app


@pytest.mark.parametrize("script", ["add-principals.sh", "provision-and-install.sh"])
@pytest.mark.parametrize("metadata", [{}, {"issued_to": "E&O 接入维护方", "purpose": '读取上下文 "原样" $(literal)'}])
@pytest.mark.parametrize("invite", [False, True])
@pytest.mark.parametrize("kind", ["human", "agent"])
@pytest.mark.parametrize("target", ["lab", "app"])
def test_signing_scripts_forward_metadata_as_intact_arguments_without_docker(tmp_path, script, metadata, invite, kind,
                                                                             target) -> None:
    source, lab, tools = tmp_path / "source", tmp_path / "lab", tmp_path / "bin"
    (source / "deploy" / "offline-release").mkdir(parents=True)
    out = lab / "out"
    out.mkdir(parents=True)
    tools.mkdir()
    principal = {"principal_id": "synthetic-principal", "type": kind, "read_only": True, **metadata}
    (out / "ids.json").write_text(json.dumps({"scope_id": "synthetic-scope", "tenant_id": "synthetic-tenant",
        "domains": {}, "principals": {"reader": principal}}))
    (out / "other.token").write_text("synthetic-placeholder")  # provision 脚本最后的只读 ls
    (lab / ".env").write_text("POSTGRES_DB=synthetic\nPOSTGRES_OWNER_USER=synthetic\nPOSTGRES_OWNER_PASSWORD=synthetic\n")
    addition = lab / "add.json"
    addition.write_text(json.dumps({"principals": {"reader": {}}}))
    recorded = tmp_path / "arguments.json"
    # 只替代 Docker 命令；执行仓库里的真实 shell，核对空格、引号与 $() 都不会被拆开或执行。
    docker = tools / "docker"
    docker.write_text(f"#!{sys.executable}\n" + '''import json, os, pathlib, sys
args = sys.argv[1:]
if "issue-credential" in args or "issue-invite" in args:
    command = "issue-invite" if "issue-invite" in args else "issue-credential"
    args = args[args.index(command):]
    pathlib.Path(os.environ["RECORDED_ARGS"]).write_text(json.dumps(args))
    print(json.dumps({"credential_id": "synthetic-id"}))
elif "status" in args:
    print(json.dumps({"policies": []}))
else:
    print("{}")
''')
    docker.chmod(0o700)
    where = {"LAB": str(lab)} if target == "lab" else {"APP": str(external_app(tmp_path)), "SPEC": str(lab / "spec.json")}
    result = subprocess.run(["bash", str(DEPLOY / script), *(["--invite"] if invite else [])], capture_output=True, text=True,
        env={**clean_env(), "SRC": str(source), **where, "ADD": str(addition),
             "OUT": str(out), "RECORDED_ARGS": str(recorded), "PATH": str(tools) + os.pathsep + os.environ["PATH"]})
    assert result.returncode == 0, result.stderr
    args = json.loads(recorded.read_text())
    inviting = invite and kind == "human"
    assert args[0] == ("issue-invite" if inviting else "issue-credential")
    flag = "--invite-file" if inviting else "--token-file"
    assert args[args.index(flag) + 1] == ("/ops/out/reader.invite" if inviting else "/ops/out/reader.token")
    assert "--read-only" in args
    for key in ("issued_to", "purpose"):
        flag = "--" + key.replace("_", "-")
        if key in metadata:
            assert args[args.index(flag) + 1] == metadata[key]
        else:
            assert flag not in args


@pytest.mark.parametrize(("change", "says"), [
    (lambda s: s["domains"].pop("company"), "company"),
    (lambda s: s["principals"]["ceo"]["roles"].update({"growth": ["CEO"]}), "不在 domains"),
    (lambda s: s["principals"]["eo-ic"]["roles"].update({"eo": ["IC", "IC"]}), "不重复"),
    (lambda s: s["principals"]["eo-ic"]["roles"].update({"eo": ["BOSS"]}), "world 角色"),
    (lambda s: s["principals"]["tianshu"]["roles"].update({"eo": ["AGENT", "DOMAIN_DRI"]}), "Agent 只持 AGENT"),
    (lambda s: s["principals"]["eo-ic"]["roles"].update({"eo": ["IC", "AGENT"]}), "人不持 AGENT"),
    (lambda s: s["principals"].update({"Bad Key": s["principals"]["eo-ic"]}), "凭证文件名"),
    (lambda s: s["principals"]["eo-ic"].update({"email": "x"}), "只能且必须"),
    (lambda s: s.update({"tenant_id": " "}), "tenant_id"),
    (lambda s: s.update({"extra": 1}), "四项"),
])
def test_a_spec_that_does_not_hold_is_refused_before_anything_is_written(change, says) -> None:
    spec = deepcopy(EXAMPLE)
    change(spec)
    with pytest.raises(ValueError, match=says):
        provision.check_spec(spec)


NOW = datetime(2026, 10, 20, 9, 0, tzinfo=timezone.utc)


def test_a_role_may_carry_an_expiry_with_a_time_zone_later_than_now() -> None:
    spec = deepcopy(EXAMPLE)
    spec["principals"]["ceo"]["roles"]["company"] = [{"role": "CEO", "valid_to": "2026-10-22T00:00:00+08:00"}]
    spec["principals"]["eo-ic"]["roles"]["eo"] = ["IC", {"role": "VERIFIER", "valid_to": "2026-10-20T09:00:01Z"}]
    spec["principals"]["tianshu"]["roles"]["eo"] = [{"role": "AGENT", "valid_to": "2026-10-21T00:00:00+00:00"}]
    provision.check_spec(spec, now=NOW)


@pytest.mark.parametrize(("entry", "says"), [
    ({"role": "CEO", "valid_to": "2026-10-22T00:00:00"}, "要带时区"),
    ({"role": "CEO", "valid_to": "2026-10-20T17:00:00+08:00"}, "要晚于现在"),
    ({"role": "CEO", "valid_to": "10/22"}, "不是 ISO 8601"),
    ({"role": "CEO", "valid_to": 1792857600}, "不是 ISO 8601"),
    ({"role": "CEO"}, "写成"),
    ({"role": "CEO", "valid_to": "2026-10-22T00:00:00+08:00", "note": "x"}, "写成"),
    ({"role": "BOSS", "valid_to": "2026-10-22T00:00:00+08:00"}, "world 角色"),
    ({"role": ["CEO"], "valid_to": "2026-10-22T00:00:00+08:00"}, "world 角色"),
])
def test_an_expiry_that_does_not_hold_is_refused(entry, says) -> None:
    spec = deepcopy(EXAMPLE)
    spec["principals"]["ceo"]["roles"]["company"] = [entry]
    with pytest.raises(ValueError, match=says):
        provision.check_spec(spec, now=NOW)


def test_the_same_role_twice_in_a_domain_is_refused_whatever_its_expiry() -> None:
    spec = deepcopy(EXAMPLE)
    spec["principals"]["ceo"]["roles"]["company"] = ["CEO", {"role": "CEO", "valid_to": "2026-10-22T00:00:00+08:00"}]
    with pytest.raises(ValueError, match="不重复"):
        provision.check_spec(spec, now=NOW)


def test_one_instant_written_in_two_time_zones_is_one_expiry() -> None:
    assert provision.assignment_key("company", {"role": "CEO", "valid_to": "2026-10-22T00:00:00+08:00"}) == (
        provision.assignment_key("company", {"role": "CEO", "valid_to": "2026-10-21T16:00:00Z"}))
    assert provision.assignment_key("company", "CEO") == ("company", "CEO", None)
    assert provision.assignment_key("company", {"domain": "company", "role": "CEO", "assignment_id": "x"}) == (
        "company", "CEO", None)


def test_a_principal_may_ask_for_a_read_only_credential_and_ids_json_records_it() -> None:
    spec = deepcopy(EXAMPLE)
    spec["principals"]["tianshu"]["read_only"] = True
    spec["principals"]["ceo"]["read_only"] = False
    provision.check_spec(spec, now=NOW)
    reader = provision.principal_row("p1", spec["principals"]["tianshu"], [])
    full = provision.principal_row("p2", spec["principals"]["ceo"], [])
    assert reader["read_only"] is True and "read_only" not in full
    assert set(full) == {"principal_id", "type", "display_name", "assignments"}  # 没写的行和以前一样


@pytest.mark.parametrize("value", ["true", 1, None, ["read"]])
def test_read_only_must_be_true_or_false(value) -> None:
    spec = deepcopy(EXAMPLE)
    spec["principals"]["tianshu"]["read_only"] = value
    with pytest.raises(ValueError, match="read_only 是 true 或 false"):
        provision.check_spec(spec, now=NOW)


def test_the_issuance_scripts_add_read_only_only_for_principals_that_ask_for_it() -> None:
    for script in ("provision-and-install.sh", "add-principals.sh"):
        text = (DEPLOY / script).read_text(encoding="utf-8")
        assert text.count("${ro:+--read-only}") == 1 and "'read' if " in text and "--read-only " not in text


# 假的 docker：每次调用的参数记一行（另记执行目录与环境）；控制面的 status 按 $STATUS_DEFAULT 给一条 scope 级创建策略
# （空就是还没装）；自带库的 postgres 默认在跑，POSTGRES_UP=0 就是没在跑；供给那一步给了 IDS_FIXTURE 就把它拷成 ids.json。
STUB_DOCKER = r'''#!/bin/bash
printf '%s\n' "$*" >> "$CALLS"
printf '%s\n' "$PWD" >> "$CALLS.pwd"
env >> "$CALLS.env"
case "$*" in
  *" ps -q postgres") [ "${POSTGRES_UP:-1}" = 0 ] || echo synthetic-container ;;
  *"/ops/provision.py "*) [ -z "${IDS_FIXTURE:-}" ] || cp "$IDS_FIXTURE" "$IDS_TARGET"; echo '{"ok": true}' ;;
  *" status "*) python3 -c "import json,os; d=os.environ['STATUS_DEFAULT']
print(json.dumps({'policies': [{'domain_id': None, 'default_contract_version': d}] if d else []}))" ;;
  *) echo '{"ok": true}' ;;
esac
'''


def install_step(tmp_path, recorded: str, status_default: str, contract: str | None = None,
                 pending: dict | None = None, script: str = "provision-and-install.sh", target: str = "lab"):
    """用假 docker 跑 provision-and-install.sh（输出目录里已有 ids.json 与凭证，只走第 5 步的安装）或 add-domains.sh，
    返回（退出码，每次 docker 调用的参数，输出）。target 是 lab（自带库）或 app（外接库）。不起容器、不连库。"""
    bin_dir, out = tmp_path / "bin", tmp_path / "lab" / "out"
    bin_dir.mkdir()
    out.mkdir(parents=True)
    (bin_dir / "docker").write_text(STUB_DOCKER)
    (bin_dir / "docker").chmod(0o755)
    (tmp_path / "lab" / ".env").write_text("POSTGRES_DB=db\nPOSTGRES_OWNER_USER=owner\nPOSTGRES_OWNER_PASSWORD=pw\n")
    (tmp_path / "lab" / "add.json").write_text("{}")
    (out / "ids.json").write_text(json.dumps({"scope_id": "S", "tenant_id": "T", "contract_version": recorded,
                                              "domains": {"company": "D1"},
                                              "principals": {"ceo": {"principal_id": "P", "type": "human"}}}))
    (out / "ceo.token").write_text("x")
    for domain_id, policy in (pending or {}).items():
        (out / f"activation-{domain_id}.json").write_text(json.dumps(policy))
    (out / "activation-pending.txt").write_text("".join(f"{domain_id}\n" for domain_id in pending or {}))
    env = clean_env()
    where = ({"LAB": str(tmp_path / "lab")} if target == "lab" else
             {"APP": str(external_app(tmp_path)), "OUT": str(out), "SPEC": str(tmp_path / "lab" / "spec.json")})
    env.update({"PATH": f"{bin_dir}:{os.environ['PATH']}", "CALLS": str(tmp_path / "calls"), "SRC": str(ROOT),
                **where, "ADD": str(tmp_path / "lab" / "add.json"),
                "STATUS_DEFAULT": status_default, **({"CONTRACT_VERSION": contract} if contract else {})})
    done = subprocess.run(["bash", str(DEPLOY / script)], env=env, capture_output=True)
    calls = (tmp_path / "calls").read_text(encoding="utf-8").splitlines() if (tmp_path / "calls").exists() else []
    return done.returncode, calls, (done.stdout + done.stderr).decode(errors="replace")


# 控制面在哪个服务里跑：自带库是覆盖了入口的 migrate，外接库是一次性服务 control。
CONTROL = {"lab": " --entrypoint tkos-governed-control migrate ", "app": " control "}


@pytest.mark.parametrize("target", ["lab", "app"])
def test_the_install_step_installs_the_materials_of_the_version_asked_for(tmp_path, target) -> None:
    code, calls, output = install_step(tmp_path, "tkos.world/0.3", "", contract="tkos.world/0.3", target=target)
    assert code == 0, output
    installs = [call.split(CONTROL[target], 1)[1] for call in calls if CONTROL[target] in call and " status " not in call]
    assert [call.split()[0] for call in installs] == ["install-profile", "install-policy", "set-registry",
                                                      "install-activation-policy"]
    assert all("world-02（tkos.world/0.3）：T" in call for call in installs)
    assert "contracts/world-profile-0.3.json" in installs[0] and "contracts/tkos-world-0.3.md" in installs[0]
    assert "contracts/world-registry-0.3.json" in installs[0]
    assert ("--contract-version tkos.world/0.3 --content-json /opt/tkos/docs/runtime-world-support-0.3.json"
            in installs[2])


@pytest.mark.parametrize(("recorded", "status_default", "contract", "says"), [
    ("tkos.world/0.2", "tkos.world/0.2", "tkos.world/0.3", "两者不一致"),        # ids.json 记的不是这次要装的
    ("tkos.world/0.2", "tkos.world/0.3", None, "多半已用 upgrade-world 升级"),   # 升级过的 scope 重跑第 5 步
    ("tkos.world/0.2", "tkos.world/0.3", "tkos.world/0.3", "两者不一致"),
    ("tkos.world/0.2", "", "tkos.world/0.4", "只能是"),
])
@pytest.mark.parametrize("target", ["lab", "app"])
def test_the_install_step_refuses_to_switch_a_scope_back_or_sideways(tmp_path, recorded, status_default, contract,
                                                                       says, target) -> None:
    code, calls, output = install_step(tmp_path, recorded, status_default, contract, target=target)
    assert code == 1 and says in output
    assert not any(" install-" in call or " set-registry " in call for call in calls)


@pytest.mark.parametrize("target", ["lab", "app"])
def test_added_domains_are_installed_with_the_version_their_policy_names(tmp_path, target) -> None:
    pending = {"D3": {"action_roles": {"world_start": ["CEO"]}, "notes": "n"},
               "D4": {"action_roles": {"world_start": ["CEO"]}, "contract_version": "tkos.world/0.3", "notes": "n"}}
    code, calls, output = install_step(tmp_path, "tkos.world/0.2", "", pending=pending, script="add-domains.sh",
                                       target=target)
    assert code == 0, output
    installs = [call for call in calls if " install-activation-policy " in call]
    assert all(CONTROL[target] in call for call in installs)
    assert [call.rsplit("--reason ", 1)[1] for call in installs] == ["world-02（tkos.world/0.2）：T：追加域",
                                                                     "world-02（tkos.world/0.3）：T：追加域"]


# 四个运维脚本：在一次性 migrate 容器里跑的 Python 脚本、清单的变量名，以及它们接着调的控制面子命令（按顺序）。
OPS = {
    "provision-and-install.sh": ("provision.py", "SPEC", ["status", "install-profile", "install-policy", "set-registry",
                                                          "install-activation-policy", "status", "issue-credential"]),
    "add-principals.sh": ("add_principals.py", "ADD", ["issue-credential"]),
    "add-domains.sh": ("add_domains.py", "ADD", ["install-activation-policy"]),
    "change-roles.sh": ("change_roles.py", "CHANGE", []),
}
OPS_IDS = {"scope_id": "S", "tenant_id": "T", "contract_version": "tkos.world/0.2", "domains": {"company": "D1"},
           "principals": {"ceo": {"principal_id": "P", "type": "human"}}}
LAB_ENV = "POSTGRES_DB=db\nPOSTGRES_OWNER_USER=owner\nPOSTGRES_OWNER_PASSWORD=pw\n"


def run_ops(tmp_path, script: str, where: dict, **extra: str):
    """用假 docker 跑一个运维脚本：scope 已供给（provision-and-install.sh 那一遍由假 docker 在供给时写出 ids.json），
    ceo 还没有凭证，company 域还没装激活策略。返回（退出码，每次调用的参数，执行目录，docker 看到的环境，输出）。"""
    bin_dir, out = tmp_path / "bin", tmp_path / "out"
    bin_dir.mkdir()
    out.mkdir()
    (bin_dir / "docker").write_text(STUB_DOCKER)
    (bin_dir / "docker").chmod(0o755)
    fixture = tmp_path / "ids-fixture.json"
    fixture.write_text(json.dumps(OPS_IDS))
    if script != "provision-and-install.sh":
        (out / "ids.json").write_text(json.dumps(OPS_IDS))
    (out / "activation-D1.json").write_text(json.dumps({"action_roles": {}, "notes": "n"}))
    (out / "activation-pending.txt").write_text("D1\n")
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"principals": {"ceo": {}}}))
    env = clean_env()
    env.update({"PATH": f"{bin_dir}:{os.environ['PATH']}", "CALLS": str(tmp_path / "calls"), "SRC": str(ROOT),
                "STATUS_DEFAULT": "", "IDS_FIXTURE": str(fixture), "IDS_TARGET": str(out / "ids.json"),
                OPS[script][1]: str(manifest), "OUT": str(out), **where, **extra})
    done = subprocess.run(["bash", str(DEPLOY / script)], env=env, capture_output=True, cwd=tmp_path)

    def read(suffix: str) -> str:
        path = tmp_path / f"calls{suffix}"
        return path.read_text(encoding="utf-8") if path.exists() else ""

    return (done.returncode, read("").splitlines(), read(".pwd").splitlines(), read(".env"),
            (done.stdout + done.stderr).decode(errors="replace"))


@pytest.mark.parametrize("script", sorted(OPS))
def test_the_external_target_runs_compose_in_the_fixed_directory_without_a_connection_string(tmp_path, script) -> None:
    app = external_app(tmp_path)
    code, calls, pwds, seen, output = run_ops(tmp_path, script, {"APP": str(app)})
    assert code == 0, output
    prefix = (f"compose --project-directory {app} -p tkos-prod-world-ontology -f compose.yaml --env-file .env "
              "run -T --rm --no-deps ")
    assert calls and all(call.startswith(prefix) for call in calls)
    assert set(pwds) == {str(app)}
    python, _, subcommands = OPS[script]
    # Python 脚本在 migrate 里跑（DATABASE_URL 是 compose 映射的迁移身份），控制面在 control 里跑。
    [run] = [call for call in calls if " --entrypoint " in call]
    assert f"-v {ROOT}/deploy/world-02/{python}:/ops/{python}:ro" in run
    assert f" --entrypoint python migrate /ops/{python} " in run
    control = prefix + f"-v {tmp_path / 'out'}:/ops/out control "
    assert all(call.startswith(control) for call in calls if call != run)
    assert [call[len(control):].split()[0] for call in calls if call != run] == subcommands
    # 连接串与口令只在 compose 的 environment 里：不在命令行，shell 也不读 .env，docker 的环境里没有它。
    for call in calls:
        assert " -e " not in call and "DATABASE_URL" not in call and "host=postgres" not in call
        assert SENTINEL not in call and "postgresql://" not in call
    assert SENTINEL not in seen and "POSTGRES_MIGRATION_URL" not in seen


@pytest.mark.parametrize("script", sorted(OPS))
def test_the_bundled_target_keeps_its_commands(tmp_path, script) -> None:
    lab = tmp_path / "lab"
    lab.mkdir()
    (lab / ".env").write_text(LAB_ENV)
    code, calls, pwds, _, output = run_ops(tmp_path, script, {"LAB": str(lab)})
    assert code == 0, output
    assert set(pwds) == {str(ROOT / "deploy" / "offline-release")}
    prefix = f"compose --env-file {lab}/.env -f compose.yaml "
    assert all(call.startswith(prefix) for call in calls)
    assert calls[0] == prefix + "ps -q postgres"
    python, _, subcommands = OPS[script]
    [run] = [call for call in calls if " --entrypoint python " in call]
    assert f" --entrypoint python migrate /ops/{python} " in run
    owner = "host=postgres port=5432 dbname=db user=owner password=pw"
    control = (prefix + f"run -T --rm --no-deps -e MIGRATION_DATABASE_URL={owner} -v {tmp_path / 'out'}:/ops/out "
               "--entrypoint tkos-governed-control migrate ")
    assert [call[len(control):].split()[0] for call in calls[1:] if call != run] == subcommands
    assert all(call.startswith(control) for call in calls[1:] if call != run)


@pytest.mark.parametrize("script", sorted(OPS))
def test_the_bundled_target_stops_when_its_own_postgres_is_not_running(tmp_path, script) -> None:
    lab = tmp_path / "lab"
    lab.mkdir()
    (lab / ".env").write_text(LAB_ENV)
    code, calls, _, _, output = run_ops(tmp_path, script, {"LAB": str(lab)}, POSTGRES_UP="0")
    assert code == 1 and "自带库的 postgres 没在跑" in output and "APP=<固定部署目录>" in output
    assert len(calls) == 1 and calls[0].endswith(" ps -q postgres")


@pytest.mark.parametrize("script", sorted(OPS))
@pytest.mark.parametrize(("where", "says"), [
    (lambda app, lab: {"APP": app, "LAB": lab}, "只给一个"),
    (lambda app, lab: {}, "要写 APP=<固定部署目录>（外接库）或 LAB=<实例目录>（自带库）"),
    (lambda app, lab: {"APP": app, "OUT": ""}, "外接库要写明 OUT"),
    (lambda app, lab: {"APP": lab}, "下没有 compose.yaml 和 .env"),
])
def test_the_target_is_named_once_and_points_at_a_fixed_directory(tmp_path, script, where, says) -> None:
    app, lab = external_app(tmp_path), tmp_path / "lab"
    lab.mkdir()
    (lab / ".env").write_text(LAB_ENV)
    code, calls, _, _, output = run_ops(tmp_path, script, where(str(app), str(lab)))
    assert code != 0 and says in output
    assert calls == []


def test_the_activation_policy_is_the_one_the_0_2_acceptance_installs() -> None:
    from acceptance.world_v02.fixture import action_roles
    policy = provision.activation_policy(REGISTRY, SUPPORT, "note")
    assert policy == {"action_roles": action_roles(), "notes": "note"}
    roles = policy["action_roles"]
    assert set(roles) == set(SUPPORT["actions"])
    assert roles["world_confirm_period_goal"] == ["CEO"] and roles["world_commit_mission"] == ["OWNER"]
    assert roles["world_confirm_mission"] == ["DOMAIN_DRI"] and roles["world_mark_core_battle"] == ["CEO"]
    assert roles["world_start"] == roles["world_grant_delegation"] == provision.WORLD_ROLES


def test_an_action_the_registry_does_not_list_is_not_opened() -> None:
    with pytest.raises(ValueError, match="world_fly"):
        provision.activation_policy(REGISTRY, {**SUPPORT, "actions": [*SUPPORT["actions"], "world_fly"]}, "note")


NOTE_02 = "world-02 eo：0.2 已实现的动作，门动作按登记门表，其余对全部 world 角色开放"


def test_a_0_2_domain_policy_is_the_same_as_before(monkeypatch) -> None:
    """0.2 的 scope 照旧：域的激活策略与以前逐字节相同（notes 原文、没有 contract_version）。"""
    monkeypatch.setattr(provision, "DOCS", ROOT / "docs")
    policy = provision.domain_activation(provision.V02, "eo")
    assert policy == provision.activation_policy(REGISTRY, SUPPORT, NOTE_02) and "contract_version" not in policy
    assert json.dumps(policy, ensure_ascii=False, indent=1) == json.dumps(
        {"action_roles": provision.activation_policy(REGISTRY, SUPPORT, "")["action_roles"], "notes": NOTE_02},
        ensure_ascii=False, indent=1)


def test_a_0_3_domain_policy_is_the_one_the_upgrade_command_installs_with_its_own_notes(monkeypatch) -> None:
    """0.3 的域策略就是 upgrade-world 给各域装的那一版（world_v03_upgrade.activation_policy），只有 notes 写域键；
    不读 DOCS（导入随包的规则），所以 DOCS 指到不存在的目录也一样。"""
    from memory_service_runtime.governed import world_v03_upgrade
    monkeypatch.setattr(provision, "DOCS", ROOT / "no-such-docs")
    policy = provision.domain_activation(provision.V03, "agents")
    installed = world_v03_upgrade.activation_policy()
    assert {k: v for k, v in policy.items() if k != "notes"} == {k: v for k, v in installed.items() if k != "notes"}
    assert list(policy) == list(installed) and policy["contract_version"] == provision.V03
    assert policy["notes"] == "world-02 agents：0.3 已实现的动作，门动作按登记门表，其余对全部 world 角色开放"
    assert {"world_accept", "world_reject"}.isdisjoint(policy["action_roles"])


def test_the_scope_policy_for_0_3_is_what_the_upgrade_command_switches_a_0_2_one_to() -> None:
    """按 0.3 新建的 scope 默认策略，与升级命令把一条 0.2 的创建策略换成的 0.3 那条，除 notes 外相同。"""
    from memory_service_runtime.governed import world_v03_upgrade
    load = lambda version: json.loads((ROOT / f"docs/contracts/world-profile-{version}.json").read_text())  # noqa: E731
    fresh = provision.scope_policy(load("0.3"), "n")
    switched = world_v03_upgrade.creation_policy(provision.scope_policy(load("0.2"), "n"))
    assert {k: v for k, v in fresh.items() if k != "notes"} == {k: v for k, v in switched.items() if k != "notes"}
    assert (fresh["default_contract_version"], fresh["default_profile_ref"]["revision"]) == ("tkos.world/0.3", "0.3.0")


def test_the_scope_policy_defaults_to_world_0_2_and_pins_its_profile() -> None:
    profile = json.loads((ROOT / "docs/contracts/world-profile-0.2.json").read_text(encoding="utf-8"))
    policy = provision.scope_policy(profile, "n")
    assert (policy["default_protocol"], policy["default_contract_version"]) == ("tkos.world", "tkos.world/0.2")
    assert policy["default_profile_ref"] == {"profile_id": profile["profile_id"], "revision": profile["revision"]}
    assert policy["allow_legacy_create"] is False and policy["experimental"] is True
    with pytest.raises(ValueError):
        provision.scope_policy(json.loads((ROOT / "docs/contracts/world-profile-0.1.json").read_text()), "n")


def test_the_env_template_gives_every_variable_the_compose_file_needs() -> None:
    env = dict(line.split("=", 1) for line in (DEPLOY / "world-02.env.example").read_text().splitlines()
               if line and not line.startswith("#"))
    compose = (ROOT / "deploy/offline-release/compose.yaml").read_text()
    assert set(re.findall(r"(?<!\$)\$\{([A-Z_]+)\}", compose)) <= set(env)
    assert (env["COMPOSE_PROJECT_NAME"], env["RUNTIME_HTTP_PORT"], env["TARGET_ARCH"]) == ("tkos-world-02", "8050", "amd64")
    assert env["RUNTIME_API_IMAGE"] == "tkos/ontology-runtime:world-02-__RELEASE__-amd64"
    assert env["RUNTIME_WORKER_IMAGE"] == "tkos/ontology-worker:world-02-__RELEASE__-amd64"
    assert all(env[name].endswith(":v0.5.0-amd64") for name in ("POSTGRES_IMAGE", "MINIO_IMAGE", "MINIO_MC_IMAGE"))


def test_the_build_takes_only_locked_wheels_for_its_architecture() -> None:
    specs = build.lock_specs((ROOT / "requirements.lock").read_text(encoding="utf-8"))
    names = {build.project_name(spec) for spec in specs}
    assert "psycopg-binary" in names and "pydantic-core" in names and len(names) == len(specs)
    assert build.project_name("psycopg_binary-3.3.5-cp312-cp312-manylinux2014_x86_64.whl") == "psycopg-binary"
    assert build.wheel_fits("pydantic_core-2.46.5-cp312-cp312-manylinux_2_17_x86_64.manylinux2014_x86_64.whl", "amd64")
    assert not build.wheel_fits("pydantic_core-2.46.5-cp312-cp312-manylinux_2_17_aarch64.manylinux2014_aarch64.whl", "amd64")
    assert build.wheel_fits("anyio-4.14.2-py3-none-any.whl", "arm64")


def test_the_smoke_expects_the_tools_of_the_0_2_mcp_face() -> None:
    from tkos_world_mcp.tools_v02 import TOOLS
    from tkos_world_mcp.tools_v03 import TOOLS as TOOLS_V03
    assert smoke.MCP_TOOLS == sorted(TOOLS)  # 0.3 的 Agent 面与 0.2 同名；另有契约之外的读（ADR-0012）。
    assert smoke.MCP_TOOLS_V03 == sorted(TOOLS_V03) == sorted(
        [*TOOLS, "world_find_events", "world_pending_gates", "world_get_connection", "world_prepare_record",
         "world_get_action_receipt", "world_get_company_context", "world_get_roster"])


def smoke_for(tmp_path, recorded=None, items=()):
    """冒烟 scope 的 ids.json（recorded 是供给时记的版本，None 就不写这一项）与一个假的列对象。"""
    ids = {"scope_id": "s", "tenant_id": "x-smoke", "domains": {key: key for key in smoke.DOMAINS},
           "principals": {key: {"principal_id": key} for key in smoke.KEYS},
           **({"contract_version": recorded} if recorded else {})}
    (tmp_path / "ids.json").write_text(json.dumps(ids))
    for key in smoke.KEYS:
        (tmp_path / f"{key}.token").write_text("not-a-credential")
    run = smoke.Smoke("http://127.0.0.1:1", tmp_path)
    asked = []

    def answer(method, path, body=None, who=None):
        asked.append((method, path, who))
        return 200, {"items": [{"contract_version": version} for version in items], "next_cursor": None}
    run.call = answer
    return run, asked


@pytest.mark.parametrize(("recorded", "items", "given", "expected"), [
    ("tkos.world/0.2", ["tkos.world/0.3"], None, "tkos.world/0.3"),   # 升级过的 scope：按对象绑定的版本
    ("tkos.world/0.2", ["tkos.world/0.2"], None, "tkos.world/0.2"),
    ("tkos.world/0.3", [], None, "tkos.world/0.3"),                   # 刚按 0.3 供给、还没有对象：ids.json
    (None, [], None, "tkos.world/0.2"),                                # 以前的 ids.json 都是 0.2
    ("tkos.world/0.2", [], "tkos.world/0.3", "tkos.world/0.3"),       # 升级过、还没有对象：要写明
    ("tkos.world/0.2", ["tkos.world/0.3"], "tkos.world/0.3", "tkos.world/0.3"),
])
def test_the_full_smoke_follows_the_scope_contract_version(tmp_path, recorded, items, given, expected) -> None:
    run, asked = smoke_for(tmp_path, recorded, items)
    assert run.follow_scope(given) == expected == run.contract
    assert asked == [("GET", "/v1/world/objects?limit=1", "ceo")]


@pytest.mark.parametrize(("items", "given"), [(["tkos.world/0.3"], "tkos.world/0.2"), (["tkos.world/0.1"], None)])
def test_the_full_smoke_stops_on_a_version_it_cannot_follow(tmp_path, items, given) -> None:
    run, _ = smoke_for(tmp_path, "tkos.world/0.2", items)
    with pytest.raises(SystemExit):
        run.follow_scope(given)


# 假的 tkos-world 与 tkos-world-mcp：记下自己被告知的 TKOS_WORLD_CONTRACT_VERSION；auto 时跟随 scope（FAKE_SCOPE_VERSION），
# 否则照告知的版本答，与真客户端一样。
FAKE_FOLLOW = """import json, os
told = os.environ.get("TKOS_WORLD_CONTRACT_VERSION")
with open(os.environ["FAKE_LAUNCHES"], "a", encoding="utf-8") as log:
    log.write(json.dumps({"program": PROGRAM, "contract_version": told}) + "\\n")
version = os.environ["FAKE_SCOPE_VERSION"] if told == "auto" else told
"""
FAKE_CLI = """import sys
command, target = sys.argv[1:3]
if command == "get":
    print(json.dumps({"business": {"object_id": target}}))
elif command == "context":
    print(json.dumps({"contract_version": version}))
else:
    print(json.dumps({"status": "committed", "result": {"contract_version": version, "event_id": "cli-event"}}))
"""
FAKE_MCP = """import anyio
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server
from tkos_world_mcp.tools_v02 import TOOLS as V02_TOOLS
from tkos_world_mcp.tools_v03 import TOOLS as V03_TOOLS


async def list_tools(ctx, params):
    names = V03_TOOLS if version == "tkos.world/0.3" else V02_TOOLS
    return types.ListToolsResult(tools=[types.Tool(name=name, input_schema={"type": "object"}) for name in names])


async def call_tool(ctx, params):
    with open(os.path.join(os.environ["TKOS_WORLD_MCP_LOG_DIR"], "calls.log"), "a", encoding="utf-8") as log:
        log.write(params.name + "\\n")
    body = ({"business": {"object_id": params.arguments["object_id"]}} if params.name == "world_get_object" else
            {"status": "committed", "result": {"contract_version": version, "event_id": "mcp-event"}})
    return types.CallToolResult(content=[types.TextContent(type="text", text=json.dumps(body))])


async def serve():
    server = Server("fake-world", on_list_tools=list_tools, on_call_tool=call_tool)
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())

anyio.run(serve)
"""


def test_the_mcp_cli_part_has_the_cli_and_the_mcp_server_follow_the_scope(tmp_path, monkeypatch) -> None:
    run, _ = smoke_for(tmp_path, "tkos.world/0.3", ["tkos.world/0.3"])
    assert run.follow_scope() == "tkos.world/0.3"
    activity = "00000000-0000-4000-8000-0000000000a1"

    def answer(method, path, body=None, who=None):
        if path == f"/v1/world/objects/{activity}":
            return 200, {"business": {"object_id": activity, "version": 3}}
        assert (method, path) == ("GET", f"/v1/world/objects/{activity}/events")
        return 200, {"events": [{"event_id": event, "principal": {"principal_id": run.pid["exec-agent"]}}
                                for event in ("cli-event", "mcp-event")]}
    run.call = answer
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for program, body in (("tkos-world", FAKE_CLI), ("tkos-world-mcp", FAKE_MCP)):
        script = tmp_path / f"{program}.py"
        script.write_text(f"PROGRAM = {program!r}\n" + FAKE_FOLLOW + body, encoding="utf-8")
        (bin_dir / program).write_text(f"#!/bin/sh\nexec '{sys.executable}' '{script}' \"$@\"\n", encoding="utf-8")
        (bin_dir / program).chmod(0o755)
    launches = tmp_path / "launches.jsonl"
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_LAUNCHES", str(launches))
    monkeypatch.setenv("FAKE_SCOPE_VERSION", "tkos.world/0.3")
    run.mcp_cli(activity)  # 每一项检查都过；不过就以 1 退出
    assert [json.loads(line) for line in launches.read_text(encoding="utf-8").splitlines()] == [
        *[{"program": "tkos-world", "contract_version": "auto"}] * 3,
        {"program": "tkos-world-mcp", "contract_version": "auto"}]


@pytest.mark.parametrize(("tenant", "allowed"), [("example-world", False), ("example-world-smoke", True)])
def test_the_full_smoke_runs_only_on_the_smoke_scope(tmp_path, tenant, allowed) -> None:
    ids = {"scope_id": "s", "tenant_id": tenant, "domains": {key: key for key in smoke.DOMAINS},
           "principals": {key: {"principal_id": key} for key in smoke.KEYS}}
    (tmp_path / "ids.json").write_text(json.dumps(ids))
    for key in smoke.KEYS:
        (tmp_path / f"{key}.token").write_text("not-a-credential")
    run = smoke.Smoke("http://127.0.0.1:1", tmp_path)
    if allowed:
        run.load_state()
        assert run.state == {"scope_id": "s", "skeleton": {}, "runs": {}}
    else:
        with pytest.raises(SystemExit):
            run.load_state()
    assert not (tmp_path / "smoke-world-02.json").exists()


def test_the_probe_takes_the_principals_the_scope_has_and_the_full_smoke_its_own_roster(tmp_path, monkeypatch) -> None:
    ids = {"scope_id": "s", "tenant_id": EO_EXAMPLE["tenant_id"], "domains": {key: key for key in EO_EXAMPLE["domains"]},
           "principals": {key: {"principal_id": key} for key in EO_EXAMPLE["principals"]}}
    (tmp_path / "ids.json").write_text(json.dumps(ids))
    for key in EO_EXAMPLE["principals"]:
        (tmp_path / f"{key}.token").write_text(f"token-of-{key}")
    probe = smoke.Smoke("http://127.0.0.1:1", tmp_path, probe_only=True)
    assert probe.keys == tuple(EO_EXAMPLE["principals"]) and set(probe.tokens) == set(EO_EXAMPLE["principals"])
    asked = []

    def answer(method, path, body=None, who=None):
        asked.append(who)
        if path == "/v1/health":
            return 200, {"ok": True, "db": True}
        if path == "/openapi.json":
            return 200, {"paths": {f"/v1/world/{n}": {} for n in range(5)}}
        return (404 if who else 401), {}
    monkeypatch.setattr(probe, "call", answer)
    probe.basics()
    assert [who for who in asked if who] == list(EO_EXAMPLE["principals"])
    with pytest.raises(SystemExit):
        smoke.Smoke("http://127.0.0.1:1", tmp_path)  # 完整冒烟仍要冒烟那套主体与域


def test_the_probe_skips_people_whose_credentials_stay_off_the_host_and_revoked_agents(tmp_path, capsys) -> None:
    """人的凭证只交本人、主机不留（ADR-0014，#217）：没有凭证文件的人主体跳过；吊销后旧文件改名留着的 Agent 也跳过；
    Agent 少了凭证文件照旧 FAIL。"""
    ids = {"scope_id": "s", "tenant_id": "t", "domains": {},
           "principals": {"ceo": {"principal_id": "1", "type": "human"}, "eo-dri": {"principal_id": "2", "type": "human"},
                          "agent": {"principal_id": "3", "type": "agent"},
                          "old-agent": {"principal_id": "4", "type": "agent"}}}
    (tmp_path / "ids.json").write_text(json.dumps(ids))
    (tmp_path / "eo-dri.token").write_text("token-of-eo-dri")
    (tmp_path / "agent.token").write_text("token-of-agent")
    (tmp_path / "old-agent.token.revoked-20261020").write_text("revoked")
    probe = smoke.Smoke("http://127.0.0.1:1", tmp_path, probe_only=True)
    assert probe.keys == ("eo-dri", "agent") and set(probe.tokens) == {"eo-dri", "agent"}
    assert "SKIP ceo（人，主机不留凭证）、old-agent（凭证已吊销）" in capsys.readouterr().out
    (tmp_path / "agent.token").unlink()
    with pytest.raises(SystemExit):
        smoke.Smoke("http://127.0.0.1:1", tmp_path, probe_only=True)
    assert "FAIL agent has a credential file" in capsys.readouterr().out
