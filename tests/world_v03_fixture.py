"""world 0.3 的真实库夹具（#169 起）：用升级命令把一个 0.2 scope 整个切到 0.3，加一个按 0.3 声明的 HTTP 驱动。

供给与 0.2 播种用 tests/test_world_v03_lifecycle_db.py 的（provision.py 建随机 tenant 的 scope，控制面装 0.2，经 HTTP
推出各状态的对象）。升级调控制面命令 ``upgrade-world``（control.upgrade_world，#174），契约 0.3 第 1.1 节的五步都在它
里面：装 0.3 的 profile 与支持登记，创建策略默认改成 0.3、各域换上 0.3 的激活策略，0.2 的对象追加绑定到 0.3，0.2 的
支持登记关掉写开关，记一条控制面事件。命令走控制面（迁移所有者），用到它的测试标 owner。
"""
from __future__ import annotations

from pathlib import Path
from uuid import uuid4

from memory_service_runtime.governed import control
from tests.test_world_v03_lifecycle_db import DOCS, World, _run

V02, V03 = "tkos.world/0.2", "tkos.world/0.3"


def upgrade(ids: dict, tmp: Path | None = None) -> list[str]:
    """用升级命令把整个 scope 切到 0.3；返回追加绑定到 0.3 的对象 id（按 id 排序）。材料随包、命令不带文件参数，
    tmp 已经用不到，留着是为了已有的调用不改。"""
    scope = ids["scope_id"]
    report = _run(control.upgrade_world, scope_id=scope, to=V03, dry_run=False)
    with control._connect() as conn:
        control._begin(conn, scope)
        rows = conn.execute(
            """SELECT object_id::text AS object_id FROM gov_object_protocol_bindings
                WHERE scope_id=%s AND contract_version=%s AND detail->>'registration'='upgrade_world'
                ORDER BY object_id""", (scope, V03)).fetchall()
    assert len(rows) == report["objects"], report
    return [row["object_id"] for row in rows]


class World03(World):
    """按 0.3 声明的 HTTP 驱动（同一批凭证）。``attempt`` 返回原始响应（prepare 被拒时是 prepare 的），``act`` 要求提交成功。
    目标默认取对象当前最新修订；状态快照这类读回不分三组的，另给 target。"""

    def body(self, action: str, oid: str | None = None, params: dict | None = None, *, contract: str = V03,
             target: dict | None = None) -> dict:
        if target is None and oid is not None:
            business = self.read(oid)["business"]
            target = {"object_id": oid, "revision_id": business["revision_id"],
                      "expected_version": business["object_version"]}
        return {"action_type": action, "contract_version": contract, "target": target, "expected_versions": [],
                "idempotency_key": f"world-03-test-{uuid4()}", "reason": "world 0.3 测试（合成数据）",
                "params": params or {}}

    def send(self, who: str, body: dict):
        prepared = self.clients[who].post("/v1/actions/prepare", json=body)
        if prepared.status_code != 200:
            return prepared
        return self.clients[who].post("/v1/actions", json={**body, "expected_versions": prepared.json()["expected_versions"]})

    def attempt(self, who: str, action: str, oid: str | None = None, params: dict | None = None, **options):
        return self.send(who, self.body(action, oid, params, **options))

    def act(self, who: str, action: str, oid: str | None = None, params: dict | None = None, **options) -> dict:
        response = self.attempt(who, action, oid, params, **options)
        assert response.status_code in (200, 201) and response.json()["status"] == "committed", (
            who, action, response.text)
        return response.json()["result"]

    def refused(self, code: str, who: str, action: str, oid: str | None = None, params: dict | None = None,
                **options) -> dict:
        response = self.attempt(who, action, oid, params, **options)
        assert response.status_code >= 400 and response.json()["error"]["code"] == code, (who, action, response.text)
        return response.json()["error"]
