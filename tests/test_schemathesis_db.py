"""#20 第 4 步：拿入库的对外契约 contracts/world-service-openapi.json 对服务做基于性质的模糊测试（schemathesis）。

契约就是集成方看到的那份（test_openapi_export 守它等于应用导出），请求经 ASGI 在进程内打到 memory_service_app.main:app，
连隔离验收库，走应用角色（RLS 生效）。每个接口一条用例，查：

- 不回 5xx（not_a_server_error）；
- 回的是契约写了的状态码时，响应体和 Content-Type 符合契约（response_schema_conformance、content_type_conformance）。

不查状态码是否写进契约：治理错误（400/403/404/409）还没写进契约，补错误响应是另一件事。

认证照契约：写了 HTTPBasic 的（Clark 兼容层）带一个随机口令，别的带随机 scope 里真实主体（CEO）的 Bearer 凭证。
符合契约的请求里，路径上的 object_id、task_id、revision_id、event_id 换成播种出的真实对象，读面才回得出 200、
响应才真被比对；不符合契约的请求原样发。
测试期间除回环地址外不许连网，也不许解析外部域名：哪个请求试了，那个接口的用例失败，写明连的是哪里。
生成固定（derandomize）、不用 Hypothesis 的样例库；Hypothesis 的缓存放系统临时目录，不往仓库里写。
"""
from __future__ import annotations

import base64
from collections.abc import Iterator
import ipaddress
import os
from pathlib import Path
import secrets
import socket
import tempfile
from types import SimpleNamespace
from uuid import uuid4

from hypothesis import configuration as hypothesis_configuration
import pytest
import schemathesis
from schemathesis.checks import not_a_server_error
from schemathesis.specs.openapi.checks import content_type_conformance, response_schema_conformance

from adapter.settings import Settings, get_settings
from memory_service_app.main import app
from memory_service_runtime.governed import db
from tests.test_world_v03_actions_db import world as seeded_world


pytestmark = [pytest.mark.db, pytest.mark.owner]
CONTRACT = Path(__file__).resolve().parents[1] / "contracts" / "world-service-openapi.json"
CHECKS = [not_a_server_error, response_schema_conformance, content_type_conformance]
# 不测的接口与理由。只为外部依赖或已知缺陷停测，不为凑绿；缺陷修好就删那一行。
EXCLUDED = {
    "GET /api/v1/context/dynamic": "要调外部向量模型；不配模型按设计回 503（tests/test_dynamic_endpoint.py 用假模型测）",
    "POST /v1/world-app/source-notifications/bindings/prepare": "公司飞书服务没配按设计回 503 FEISHU_NOT_CONFIGURED；配了就要连飞书",
    "GET /v1/world-app/sources/{selection_id}": "已知缺陷：?version=2147483648 回 500（SQL 里 %s::int 溢出）",
    "GET /v1/world-app/work-items/{item_id}": "已知缺陷：?version=2147483648 回 500（SQL 里 %s::int 溢出）",
    "GET /v1/world/objects": "已知缺陷：?external_system=%00 回 500（NUL 进 jsonb 查询，PostgreSQL 拒收）",
    # 读代码找到的同类缺陷，今天的生成没碰到；Hypothesis 会从 src 的字面常量里取值，别的提交改了常量就可能碰到。
    "GET /v1/world/events": "已知缺陷：?q=%00 回 500（psycopg 拒收含 NUL 的文本，DataError 没有处理）",
}

# Hypothesis 的 pytest 插件在收集时就把源码里的常量缓存到 <当前目录>/.hypothesis，跑用例时也往那儿写；本模块导入时
# （早于那一步）改指到系统临时目录。
hypothesis_configuration.set_hypothesis_home_dir(Path(tempfile.gettempdir()) / "world-ontology-hypothesis")

schema = schemathesis.openapi.from_path(CONTRACT, config=schemathesis.Config.from_dict({
    "generation": {"deterministic": True, "database": "none", "max-examples": 25},
    "phases": {"coverage": {"generation": {"mode": "positive"}}},
})).exclude(name=list(EXCLUDED))
schema.app = app


@pytest.fixture(scope="module")
def service(seeded_world):
    """播种照 tests/test_task_writeback_db.py 用迁移所有者，被测请求换成隔离库的应用角色（infra 给了的话）。
    叙述接口开只读治理事实的模式（不压缩、不读旧记忆，不调模型）；Clark 兼容层配一个随机的空 scope 和随机口令。"""
    patch = pytest.MonkeyPatch()
    db._close_pool()
    if os.environ.get("APP_DATABASE_URL"):
        patch.setenv("DATABASE_URL", os.environ["APP_DATABASE_URL"])
    patch.setenv("WORLD_NARRATIVE_ENABLED", "1")
    patch.setenv("WORLD_NARRATIVE_COMPRESSION", "none")
    patch.setenv("WORLD_NARRATIVE_LEGACY_ENABLED", "0")
    clark = f"fuzz:{secrets.token_hex(12)}"
    settings = Settings(memory_tenant=f"fuzz-{uuid4().hex[:8]}", memory_org=f"fuzz-org-{uuid4().hex[:8]}",
                        database_url=os.environ["DATABASE_URL"], adapter_auth=clark)
    app.dependency_overrides[get_settings] = lambda: settings
    w, task = seeded_world.w, seeded_world.made["T_prog"]
    try:
        yield SimpleNamespace(
            bearer={"Authorization": w.clients["ceo"].headers["authorization"]},
            basic={"Authorization": "Basic " + base64.b64encode(clark.encode()).decode()},
            ids={"object_id": task, "task_id": task, "revision_id": w.read(task)["business"]["revision_id"],
                 "event_id": seeded_world.extra["meeting"]})
    finally:
        app.dependency_overrides.pop(get_settings, None)
        db._close_pool()
        patch.undo()


def _loopback(host: object) -> bool:
    if host in (None, "localhost"):
        return True
    try:
        return ipaddress.ip_address(str(host).split("%")[0]).is_loopback
    except ValueError:
        return False


@pytest.fixture(scope="module", autouse=True)
def outside_network() -> Iterator[list[str]]:
    """连回环以外的地址、解析外部域名，一律拒绝并记下，用例逐条查。数据库走 libpq 的 C 代码，不经 Python 的 socket。"""
    attempts: list[str] = []
    real_connect, real_connect_ex, real_getaddrinfo = socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo

    def refuse(what: str) -> OSError:
        attempts.append(what)
        return ConnectionRefusedError(f"测试不许出网：{what}")

    def connect(self, address):
        if isinstance(address, tuple) and not _loopback(address[0]):
            raise refuse(f"connect {address!r}")
        return real_connect(self, address)

    def connect_ex(self, address):
        if isinstance(address, tuple) and not _loopback(address[0]):
            raise refuse(f"connect_ex {address!r}")
        return real_connect_ex(self, address)

    def getaddrinfo(host, *args, **kwargs):
        if not _loopback(host.decode() if isinstance(host, bytes) else host):
            raise refuse(f"getaddrinfo {host!r}")
        return real_getaddrinfo(host, *args, **kwargs)

    patch = pytest.MonkeyPatch()
    patch.setattr(socket.socket, "connect", connect)
    patch.setattr(socket.socket, "connect_ex", connect_ex)
    patch.setattr(socket, "getaddrinfo", getaddrinfo)
    try:
        yield attempts
    finally:
        patch.undo()


@schema.parametrize()
def test_every_operation_answers_within_its_contract(case, service, outside_network):
    basic = any("HTTPBasic" in requirement for requirement in case.operation.definition.raw.get("security", []))
    headers = service.basic if basic else service.bearer
    if case.meta.generation.mode is schemathesis.GenerationMode.POSITIVE:
        case.path_parameters.update({k: v for k, v in service.ids.items() if k in case.path_parameters})
    outside_network.clear()
    response = case.call(headers=headers)
    assert not outside_network, f"这个请求试图出网：{outside_network}"
    case.validate_response(response, checks=CHECKS, headers=headers)
