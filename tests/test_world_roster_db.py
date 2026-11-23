"""名册（锁版契约之外的读，ADR-0012）经真 API 在隔离栈上测。

两个随机 tenant 的 scope，都用 provision.py --contract-version tkos.world/0.3 直接按 0.3 供给，控制面装 0.3 的材料、签凭证
（同 test_world_event_search_db.py）。A 有公司、E&O 与一个没装激活策略的新域：CEO 两个域，E&O 的 DRI 带到期时间，Agent
两个域，一位持只读凭证的 IC；另四位 IC 的处境用迁移所有者的 SQL 合成——指派被撤、已到期、还没生效、主体停用。B 只有公司域
与它的 CEO。另有一个 bootstrap.seed_scope 播种的 legacy v0.2 scope，没有 tkos.world 的支持登记。

对照值不从被测函数推：生效指派取自供给时的 ids.json 与各人自己的 GET /v1/whoami，激活策略的摘要取自控制事件。
装材料、签凭证与合成处境走控制面（迁移所有者），标 owner。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest

from memory_service_runtime.governed import bootstrap, control, db, world_roster
from tests.test_world_agent_face_v03_db import _serve
from tests.test_world_v03_lifecycle_db import _run, provision
from tests.world_v03_fixture import DOCS, V03, World03

pytestmark = [pytest.mark.db, pytest.mark.owner]
ROOT = Path(__file__).resolve().parents[1]
EFFECTIVE = ("ceo", "dri", "agent", "reader")
# 合成的处境 -> 那个人唯一一条指派在名册里的状态与他的处境
SITUATIONS = {"leaver": ("revoked", "no_role"), "lapsed": ("expired", "no_role"),
              "newcomer": ("scheduled", "no_role"), "suspended": ("suspended", "inactive")}


def _spec_a() -> dict:
    until = (datetime.now(timezone.utc) + timedelta(days=30)).replace(microsecond=0).isoformat()
    people = {key: {"type": "human", "display_name": f"Synthetic {key}", "roles": {"eo": ["IC"]}} for key in SITUATIONS}
    return {
        "domains": {"company": "合成公司域", "eo": "E&O（合成责任单元）", "fresh": "合成新域（未开门）"},
        "principals": {
            "ceo": {"type": "human", "display_name": "Synthetic CEO", "roles": {"company": ["CEO"], "eo": ["CEO"]}},
            "dri": {"type": "human", "display_name": "Synthetic E&O DRI",
                    "roles": {"eo": [{"role": "DOMAIN_DRI", "valid_to": until}]}},
            "agent": {"type": "agent", "display_name": "Synthetic service agent",
                      "roles": {"company": ["AGENT"], "eo": ["AGENT"]}},
            "reader": {"type": "human", "display_name": "Synthetic reader", "roles": {"eo": ["IC"]}, "read_only": True},
            **people},
        "notes": "名册测试（合成数据）"}


SPEC_B = {"domains": {"company": "合成公司域 B"},
          "principals": {"ceo": {"type": "human", "display_name": "Synthetic CEO B", "roles": {"company": ["CEO"]}}},
          "notes": "名册测试：另一个 scope（合成数据）"}


def _provision(tmp: Path, label: str, spec: dict, closed: tuple[str, ...] = ()) -> tuple[dict, dict[str, str]]:
    """直接按 0.3 供给一个随机 tenant 的 scope，装 0.3 的 profile、默认策略、支持登记与激活策略（closed 里的域不装），
    给每个主体签一枚一天有效的凭证（ids.json 记了 read_only 的签只读凭证），读进内存后删掉文件。"""
    out = tmp / f"out-{label}"
    (tmp / f"{label}.json").write_text(json.dumps(
        {**spec, "tenant_id": f"runtime-acceptance-world-roster-{label}-{uuid4().hex[:12]}"}, ensure_ascii=False),
        encoding="utf-8")
    patch = pytest.MonkeyPatch()
    patch.setattr(sys, "argv", ["provision.py", str(tmp / f"{label}.json"), str(out), "--contract-version", V03])
    try:
        provision.main()
    finally:
        patch.undo()
    ids = json.loads((out / "ids.json").read_text(encoding="utf-8"))
    scope = ids["scope_id"]
    _run(control.install_profile, scope_id=scope, profile_json=str(DOCS / "contracts/world-profile-0.3.json"),
         contract_file=str(DOCS / "contracts/tkos-world-0.3.md"),
         world_registry_file=str(DOCS / "contracts/world-registry-0.3.json"))
    _run(control.install_policy, scope_id=scope, domain_id=None, content_json=str(out / "scope-policy.json"))
    _run(control.set_registry, scope_id=scope, protocol_id="tkos.world", contract_version=V03,
         content_json=str(DOCS / "runtime-world-support-0.3.json"))
    for key, domain_id in ids["domains"].items():
        if key not in closed:
            _run(control.install_activation_policy, scope_id=scope, domain_id=domain_id,
                 content_json=str(out / f"activation-{domain_id}.json"))
    tokens = {}
    for key, principal in ids["principals"].items():
        path = tmp / f"{label}-{key}.token"
        _run(control.issue_credential, scope_id=scope, principal_id=principal["principal_id"], label=key,
             expires_in_days=1, token_file=str(path), read_only=principal.get("read_only", False))
        tokens[key] = path.read_text(encoding="utf-8").strip()
        path.unlink()
    return ids, tokens


def _synthesize(ids: dict) -> None:
    """合成四种处境（迁移所有者的 SQL，每人一条指派）：撤掉、已到期、明天才生效、主体停用。"""
    scope, pid = ids["scope_id"], {key: p["principal_id"] for key, p in ids["principals"].items()}
    with control._connect() as conn:
        control._begin(conn, scope)
        for key, sql in (
                ("leaver", "UPDATE gov_role_assignments SET active=false"),
                ("lapsed", "UPDATE gov_role_assignments SET valid_from=clock_timestamp()-interval '2 days',"
                           " valid_to=clock_timestamp()-interval '1 day'"),
                ("newcomer", "UPDATE gov_role_assignments SET valid_from=clock_timestamp()+interval '1 day'"),
                ("suspended", "UPDATE gov_principals SET active=false")):
            assert conn.execute(sql + " WHERE scope_id=%s AND principal_id=%s", (scope, pid[key])).rowcount == 1


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    from memory_service_app.main import app
    patch = pytest.MonkeyPatch()
    patch.setenv("MIGRATION_DATABASE_URL", os.environ["DATABASE_URL"])
    patch.setattr(provision, "DOCS", DOCS)
    db._close_pool()
    tmp = tmp_path_factory.mktemp("world-roster")
    server = thread = None
    try:
        ids, tokens = _provision(tmp, "a", _spec_a(), closed=("fresh",))
        ids_b, tokens_b = _provision(tmp, "b", SPEC_B)
        _synthesize(ids)
        server, thread, url = _serve(app)
        yield SimpleNamespace(ids=ids, ids_b=ids_b, tokens=tokens, url=url,
                              w=World03(ids, tokens), w_b=World03(ids_b, tokens_b),
                              pid={key: p["principal_id"] for key, p in ids["principals"].items()},
                              domain=ids["domains"])
    finally:
        if server is not None:  # 先收掉 API，再关连接池
            server.should_exit = True
            thread.join(30)
        db._close_pool()
        patch.undo()


def _get(client, **query):
    return client.get("/v1/world/roster", params=query)


def _roster(client, **query) -> dict:
    response = _get(client, **query)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    return response.json()


def _moment(text: str | None) -> datetime | None:
    return None if text is None else datetime.fromisoformat(text.replace("Z", "+00:00"))


def _held(body: dict, principal_id: str) -> set[tuple[str, str, datetime | None]]:
    return {(item["domain"]["domain_id"], item["role"], _moment(item["valid_to"])) for item in body["assignments"]
            if item["principal"]["principal_id"] == principal_id}


def _provisioned(world, key: str) -> set[tuple[str, str, datetime | None]]:
    return {(world.domain[row["domain"]], row["role"], _moment(row.get("valid_to")))
            for row in world.ids["principals"][key]["assignments"]}


def _assignment_ids(world, keys) -> set[str]:
    return {row["assignment_id"] for key in keys for row in world.ids["principals"][key]["assignments"]}


# ------------------------------------------------------------------ 与 whoami、供给清单同一口径
def test_every_principal_s_in_force_assignments_match_whoami_and_the_provisioned_spec(world):
    everyone = _roster(world.w.clients["ceo"])
    for key in EFFECTIVE:
        who = world.w.clients[key].get("/v1/whoami")
        assert who.status_code == 200, (key, who.text)
        from_whoami = {(item["domain_id"], item["role"], _moment(item["valid_to"])) for item in who.json()["assignments"]}
        assert _held(everyone, world.pid[key]) == from_whoami == _provisioned(world, key), key
        own = _roster(world.w.clients[key], principal_id=world.pid[key])
        assert _held(own, world.pid[key]) == from_whoami and [p["standing"] for p in own["principals"]] == ["effective"]
    assert {item["assignment_id"] for item in everyone["assignments"]} == _assignment_ids(world, EFFECTIVE)
    for key in SITUATIONS:
        assert world.w.clients[key].get("/v1/whoami").status_code == 403, key
        response = _get(world.w.clients[key])
        assert response.status_code == 403 and response.json()["error"]["code"] == "FORBIDDEN", key
        assert _held(everyone, world.pid[key]) == set()


def test_status_all_gives_each_assignment_its_status_and_each_principal_its_standing(world):
    full = _roster(world.w.clients["ceo"], status="all")
    expected = {row["assignment_id"]: SITUATIONS.get(key, ("in_force", None))[0]
                for key, principal in world.ids["principals"].items() for row in principal["assignments"]}
    assert {item["assignment_id"]: item["status"] for item in full["assignments"]} == expected
    assert {item["principal_id"]: item["standing"] for item in full["principals"]} == {
        world.pid[key]: SITUATIONS[key][1] if key in SITUATIONS else "effective" for key in world.pid}
    current = _roster(world.w.clients["ceo"])
    assert {item["principal_id"] for item in current["principals"]} == {world.pid[key] for key in EFFECTIVE}
    assert current["digest"] != full["digest"] and current["status"] == "current" and full["status"] == "all"


def test_domains_carry_their_activation_state_and_filters_take_a_slice(world):
    with control._connect() as conn:
        control._begin(conn, world.ids["scope_id"])
        installed = {row["detail"]["domain_id"]: row["detail"] for row in conn.execute(
            "SELECT detail FROM gov_protocol_control_events WHERE scope_id=%s AND event_type='install_activation_policy'",
            (world.ids["scope_id"],)).fetchall()}
    everyone = _roster(world.w.clients["dri"])
    domains = {item["domain_id"]: item for item in everyone["domains"]}
    assert set(domains) == set(world.domain.values()) and set(installed) == {world.domain["company"], world.domain["eo"]}
    for domain_id, detail in installed.items():
        activation = domains[domain_id]["activation"]
        assert (activation["status"], activation["content_sha256"], activation["policy_seq"], activation["actions"],
                activation["contract_version"]) == ("installed", detail["content_sha256"], detail["policy_seq"],
                                                    len(detail["actions"]), V03)
    assert domains[world.domain["fresh"]]["activation"] == {"status": "missing"}

    eo = _roster(world.w.clients["agent"], domain_id=world.domain["eo"])
    assert [item["domain_id"] for item in eo["domains"]] == [world.domain["eo"]]
    assert {item["domain"]["domain_id"] for item in eo["assignments"]} == {world.domain["eo"]}
    assert {item["principal_id"] for item in eo["principals"]} == {world.pid[key] for key in EFFECTIVE}
    dri = _roster(world.w.clients["agent"], principal_id=world.pid["dri"], domain_id=world.domain["company"])
    assert ([p["principal_id"] for p in dri["principals"]], [d["domain_id"] for d in dri["domains"]],
            dri["assignments"]) == ([world.pid["dri"]], [world.domain["company"]], [])
    assert dri["filters"] == {"domain_ids": [world.domain["company"]], "principal_ids": [world.pid["dri"]]}


def test_an_upper_case_id_names_the_same_slice_and_one_unknown_name_in_a_pair_is_404(world):
    eo, ceo = world.domain["eo"], world.w.clients["ceo"]
    upper, lower = ({key: value for key, value in _roster(ceo, domain_id=named, status="all").items() if key != "as_of"}
                    for named in (eo.upper(), eo))
    assert upper == lower and upper["filters"] == {"domain_ids": [eo], "principal_ids": None}
    for query in ({"domain_id": eo, "principal_id": str(uuid4())},
                  {"domain_id": str(uuid4()), "principal_id": world.pid["dri"]}):
        response = _get(ceo, **query)
        assert response.status_code == 404 and response.json()["error"]["code"] == "NOT_FOUND", query


# ------------------------------------------------------------------ 读权限与 scope 隔离
def test_read_permission_and_scope_isolation(world):
    a, b = world.w.clients, world.w_b.clients
    assert _get(a["leaver"]).status_code == 403
    for key in ("agent", "reader"):  # Agent 与只读凭证都能读
        assert _roster(a[key])["scope"]["scope_id"] == world.ids["scope_id"]
    ceo_b = world.ids_b["principals"]["ceo"]["principal_id"]
    for client, query in ((a["ceo"], {"domain_id": world.ids_b["domains"]["company"]}), (a["ceo"], {"principal_id": ceo_b}),
                          (b["ceo"], {"domain_id": world.domain["eo"]}), (b["ceo"], {"principal_id": world.pid["ceo"]}),
                          (a["reader"], {"domain_id": str(uuid4())})):
        response = _get(client, **query)
        assert response.status_code == 404 and response.json()["error"]["code"] == "NOT_FOUND", query
    seen_a, seen_b = (_roster(client, status="all") for client in (a["ceo"], b["ceo"]))

    def ids_in(body: dict) -> set[str]:
        return ({item["domain_id"] for item in body["domains"]} | {item["principal_id"] for item in body["principals"]}
                | {item["assignment_id"] for item in body["assignments"]})

    assert ids_in(seen_b) == {world.ids_b["domains"]["company"], ceo_b,
                              *(row["assignment_id"] for row in world.ids_b["principals"]["ceo"]["assignments"])}
    assert not ids_in(seen_a) & ids_in(seen_b) and seen_b["scope"]["scope_id"] == world.ids_b["scope_id"]


def test_a_scope_without_tkos_world_support_answers_409(world):
    from fastapi.testclient import TestClient
    from memory_service_app.main import app
    label = uuid4().hex[:12]
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        legacy = bootstrap.seed_scope(conn, f"runtime-acceptance-world-roster-legacy-{label}",
                                      f"runtime-acceptance-world-roster-legacy-company-{label}")
    client = TestClient(app, headers={"Authorization": f"Bearer {legacy['actors']['ceo']['token']}"})
    assert client.get("/v1/whoami").status_code == 200
    response = _get(client)
    assert response.status_code == 409 and response.json()["error"]["code"] == "PROTOCOL_NOT_SUPPORTED", response.text
    assert _roster(world.w.clients["ceo"])["scope"]["scope_id"] == world.ids["scope_id"]


def test_a_scope_upgraded_from_0_2_reads_the_roster_whichever_version_s_registry_is_newest(world, tmp_path, monkeypatch):
    """线上的 scope 都是按 0.2 供给、再 upgrade-world 到 0.3 的：升级后 tkos.world 最新的一条登记是冻结写入的 0.2。名册认
    的是任一受支持版本的最新登记许读，所以之后只关掉 0.2 的读、0.3 仍许读时照旧 200。"""
    from fastapi.testclient import TestClient
    from memory_service_app.main import app
    from tests import test_world_02_add_domains as world_02

    out = world_02._provision(tmp_path, monkeypatch, "roster-upgraded", None)
    ids = world_02._install_world(out, world_02.V02)
    scope = ids["scope_id"]
    client = TestClient(app, headers={"Authorization": f"Bearer {world_02._ceo_token(tmp_path, ids)}"})
    world_02._control(control.upgrade_world, scope, to=V03, dry_run=False)
    assert _roster(client)["scope"]["scope_id"] == scope

    with control._connect() as conn:
        control._begin(conn, scope)
        frozen = conn.execute(
            """SELECT content FROM gov_protocol_support_registry
                WHERE scope_id=%s AND protocol_id='tkos.world' AND contract_version=%s
                ORDER BY registry_seq DESC LIMIT 1""", (scope, world_02.V02)).fetchone()["content"]
    read_off = tmp_path / "v02-read-off.json"
    read_off.write_text(json.dumps({**frozen, "can_read": False}), encoding="utf-8")
    world_02._control(control.set_registry, scope, protocol_id="tkos.world", contract_version=world_02.V02,
                      content_json=str(read_off))
    assert _roster(client)["scope"]["scope_id"] == scope


# ------------------------------------------------------------------ 只读
def _footprint(scope_id: str) -> tuple[int, dict[str, int]]:
    """本 scope 的 auth_epoch 与库里每张表的行数（迁移所有者连接）。"""
    with control._connect() as conn:
        control._begin(conn, scope_id)
        epoch = conn.execute("SELECT auth_epoch FROM gov_scopes WHERE scope_id=%s", (scope_id,)).fetchone()["auth_epoch"]
        tables = [row["table_name"] for row in conn.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema='public' AND table_type='BASE TABLE'"
            " ORDER BY table_name").fetchall()]
        return epoch, {name: conn.execute(f'SELECT count(*) AS n FROM public."{name}"').fetchone()["n"]
                       for name in tables}


def test_the_read_writes_nothing(world):
    before = _footprint(world.ids["scope_id"])
    a = world.w.clients
    for client, query in ((a["ceo"], {}), (a["reader"], {"status": "all"}), (a["agent"], {"domain_id": world.domain["eo"]})):
        _roster(client, **query)
    assert _get(a["leaver"]).status_code == 403 and _get(a["ceo"], domain_id=str(uuid4())).status_code == 404
    assert _footprint(world.ids["scope_id"]) == before
    with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
        with db.transaction(world.tokens["ceo"]) as (conn, ctx):
            world_roster.read(conn, ctx, world_roster.Selection())
            conn.execute("UPDATE gov_scopes SET auth_epoch=auth_epoch+1 WHERE scope_id=%s", (ctx.scope_id,))
    assert _footprint(world.ids["scope_id"]) == before


# ------------------------------------------------------------------ MCP
def test_the_0_3_mcp_reads_the_roster_through_the_real_api_also_with_a_read_only_credential(world, tmp_path):
    pytest.importorskip("mcp")
    import anyio
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    calls = ({"domain_id": world.domain["eo"]}, {"status": "all"}, {"status": "everything"})

    async def session_run(key: str):
        params = StdioServerParameters(command=sys.executable, args=["-m", "tkos_world_mcp.cli"], cwd=str(ROOT), env={
            "PYTHONPATH": str(ROOT / "src"), "TKOS_WORLD_API_URL": world.url, "TKOS_WORLD_AGENT_TOKEN": world.tokens[key],
            "TKOS_WORLD_MCP_LOG_DIR": str(tmp_path / key), "TKOS_WORLD_CONTRACT_VERSION": V03})
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            names = {tool.name for tool in (await session.list_tools()).tools}
            return names, [await session.call_tool("world_get_roster", arguments) for arguments in calls]

    def without_clock(body: dict) -> dict:
        return {key: value for key, value in body.items() if key != "as_of"}

    for key in ("agent", "reader"):
        names, results = anyio.run(session_run, key)
        assert "world_get_roster" in names and ("world_record_event" in names) == (key == "agent"), key
        assert [result.is_error for result in results] == [False, False, True], key  # status 不在枚举里，发请求之前就拒绝
        for arguments, result in zip(calls, results[:2]):
            assert without_clock(json.loads(result.content[0].text)) == without_clock(
                _roster(world.w.clients[key], **arguments)), (key, arguments)
        assert world.tokens[key] not in "".join(path.read_text() for path in (tmp_path / key).iterdir())
