"""tkos-world-mcp 的参数兼容：新版 Codex 会把不收字符串的参数（对象、数组、整数，以及对象或 null）当 JSON 字符串传，
server 在校验之前按 schema 解析回来（server._coerced）。用例按 0.1、0.2、0.3 三个面的工具表生成：用 mcp 客户端经 stdio
拉起 server 子进程、打假的 HTTP 面，握手时照 Codex 报 clientInfo。

每个工具用一份覆盖全部参数的有效参数跑三遍：原样；把 schema 类型里没有 string 的顶层参数换成 JSON 字符串（Codex 的
传法）；逐层都换（里层先换，外层的字符串里带着里层的字符串）。三遍发到 HTTP 面的请求逐字相同（幂等键固定），交给调用方
的返回与运行日志里的参数也相同；日志的 coerced 是解析回来的路径，client 是握手时报的客户端，stderr 只在第一次调用时打
一行客户端。反例：每个这样的位置换成解析不了的字符串或解析出来类型不对的 JSON，照旧 INVALID_ARGUMENTS——报错与直接按
原 schema 校验原样参数时一致，另带 client——不发请求。工具表里新加的工具或参数，没在 EXAMPLES 里给出有效参数就先让这里
失败；给了就自动进正例与反例。不连数据库，也不启动真 API。
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

import anyio
import httpx
import jsonschema
import pytest

pytest.importorskip("mcp")
from mcp import types  # noqa: E402

from tests import test_world_mcp as v01, test_world_mcp_v02 as v02, test_world_mcp_v03 as v03  # noqa: E402
from tkos_world_mcp import server  # noqa: E402

V01, V02, V03 = "tkos.world/0.1", "tkos.world/0.2", "tkos.world/0.3"
# Codex 握手时报的名字（读 Codex 源码确认过）；版本是测试值。
CODEX = types.Implementation(name="codex-mcp-client", version="0.0.0-test")
CLIENT = {"name": "codex-mcp-client", "version": "0.0.0-test"}
BUDGET = {"max_chars": 2000, "max_events_per_object": 3}
# 每个工具一份有效参数，覆盖 schema 里的全部参数（嵌套对象的每个字段也给）；写工具另带按工具名固定的幂等键（example）。
EXAMPLES_01 = {
    "world_get_object": {"object_id": v01.OBJ, "version": 2},
    "world_get_context": {"object_id": v01.OBJ, "question": "为什么做？", "budget": BUDGET, "recent_days": 7},
    "world_get_events": {"object_id": v01.OBJ, "since": "2026-09-23T08:00:00+08:00"},
    "world_get_state": {"object_id": v01.OBJ, "as_of": "2026-09-24T00:00:00Z"},
    "world_revise_object": {"target": {"object_id": v01.OBJ, "revision_id": v01.REV, "expected_version": 5},
                            "payload": {"blocks": {"instruction": {"text": "改用新脚本。"}}}, "declaration": v01.DECLARATION},
    "world_refresh_state": {"payload": {"title": "9/24 进展", "subject_ref": f"{v01.OBJ}@3", "as_of": "2026-09-24T00:00:00Z"},
                            "declaration": v01.DECLARATION},
    "world_record_event": {"category": "meeting", "subject_refs": [f"{v01.OBJ}@3"], "occurred_at": "2026-09-24T00:00:00Z",
                           "content": {"text": "会议纪要。"}, "supersedes_event_id": v01.EVENT, "declaration": v01.DECLARATION},
}
_CONTENT = {"text": "会上定了改法", "refs": [f"event:{v02.EVENT}"], "artifacts": ["https://example.test/d"]}
_ISSUE = f"{v02.SNAPSHOT}@1#issues/iss-1"
EXAMPLES_02 = {  # 0.3 契约 Agent 面上的工具与参数逐个同 0.2（test_world_mcp_v03 钉住），用同一份
    "world_get_object": {"object_id": v02.TASK, "version": 2},
    "world_get_context": {"object_id": v02.TASK, "question": "为什么做？", "budget": BUDGET, "recent_days": 7},
    "world_get_events": {"object_id": v02.TASK, "since": "2026-09-23T08:00:00+08:00"},
    "world_get_state": {"object_id": v02.TASK, "as_of": "2026-09-28T00:00:00Z"},
    "world_list_objects": {"unit_id": v02.UNIT, "domain_id": v02.UNIT, "type": "Mission", "period": "2026-10",
                           "external_system": "tianshu", "external_id": "card:12", "limit": 20, "cursor": "cursor-2"},
    "world_record_event": {"category": "correction", "subject_refs": [f"{v02.TASK}@3#acceptance/ac-1", f"{v02.TASK}@3"],
                           "occurred_at": "2026-09-28T01:00:00Z", "content": _CONTENT, "supersedes_event_id": v02.EVENT,
                           "declaration": v02.DECLARATION},
    "world_refresh_state": {"payload": {"title": "进展", "subject_ref": f"{v02.TASK}@3", "as_of": "2026-09-28T02:00:00Z",
                                        "payload_type": "execution_state", "source_event_refs": [f"event:{v02.EVENT}"],
                                        "blocks": {"progress": {"text": "改了一半"}}}, "declaration": v02.DECLARATION},
    "world_revise_object": {"target": v02.TARGET, "payload": {"blocks": {"plan": {"components": [
        {"id": "p-1", "type": "plan_item", "text": "先写测试"}]}}}, "declaration": v02.DECLARATION},
    "world_start": {"target": v02.TARGET, "content": _CONTENT, "outcome": "withdrawn", "supersedes_event_id": v02.START,
                    "declaration": v02.DECLARATION},
    "world_deliver": {"target": v02.TARGET, "content": _CONTENT, "outcome": "withdrawn", "supersedes_event_id": v02.START,
                      "declaration": v02.DECLARATION},
    "world_raise_issue": {"issue_ref": _ISSUE, "content": _CONTENT, "declaration": v02.DECLARATION},
    "world_route_issue": {"issue_ref": _ISSUE, "to_principal_id": v02.AGENT, "content": _CONTENT,
                          "declaration": v02.DECLARATION},
    "world_return_issue": {"issue_ref": _ISSUE, "content": _CONTENT, "declaration": v02.DECLARATION},
}
EXAMPLES_03 = {**EXAMPLES_02,  # 契约外读工具的整数参数也可能被客户端传成字符串。
               "world_get_company_context": {"question": "跨人卡点", "max_chars": 9000, "object_limit": 20,
                                             "recent_days": 10, "max_events_per_object": 3, "cursor": "company-page-1"},
               "world_get_connection": {},
               "world_prepare_record": {**EXAMPLES_02["world_record_event"], "idempotency_key": "coercion-record-prepare-0001"},
               "world_get_action_receipt": {"receipt_id": v03.EVENT},
               "world_find_events": {"category": "meeting", "occurred_from": "2026-10-20T08:00:00+08:00",
                                     "occurred_to": "2026-10-20T18:00:00Z", "subject": v02.TASK, "principal": v02.AGENT,
                                     "on_behalf_of": v02.REV, "cites": v02.EVENT, "q": "会上定了", "limit": 20,
                                     "cursor": "cursor-2"},
               "world_pending_gates": {"principal": v03.PERSON},
               "world_get_roster": {"domain_id": v02.TASK, "principal_id": v02.AGENT, "status": "all"}}
FACES = {V01: (v01.FakeApi, EXAMPLES_01), V02: (v02.FakeApi, EXAMPLES_02), V03: (v03.FakeApi, EXAMPLES_03)}
# 解析不了的字符串：不完整；带 NaN（Python 的 json 默认认，严格的 JSON 不认）；嵌套深得解析器递归出错。
UNPARSEABLE = ["{", '{"x": NaN}', "[" * 10000]
# 各 JSON 类型的一个值：schema 不收这个类型时，它就是「解析出来类型不对」的反例（1.5 也不是整数）。
OF_TYPE = {"array": "[]", "object": "{}", "string": '"x"', "number": "1.5", "boolean": "true", "null": "null"}


def example(version: str, name: str) -> dict:
    """工具 name 的有效参数；写工具另带按工具名固定的幂等键，几遍的请求才逐字相同。"""
    arguments = FACES[version][1][name]
    return arguments if name in server.face_for(version).reads else {**arguments, "idempotency_key": f"mcp-coerce-{name}"}


def kinds(schema: dict) -> list[str]:
    kind = schema.get("type")
    return [kind] if isinstance(kind, str) else list(kind or [])


def coercible(schema: dict) -> bool:
    """schema 类型里没有 string：传成 JSON 字符串的，server 会解析回来。"""
    return bool(kinds(schema)) and "string" not in kinds(schema)


def children(value: Any, schema: dict, path: str = ""):
    """value 里有 schema 描述的下一层：对象按 properties，数组按 items；给出 (键或下标, 值, schema, 路径)。"""
    properties, items = schema.get("properties"), schema.get("items")
    if isinstance(value, dict) and isinstance(properties, dict):
        for key, item in value.items():
            if key in properties:
                yield key, item, properties[key], f"{path}.{key}" if path else key
    if isinstance(value, list) and isinstance(items, dict):
        for index, item in enumerate(value):
            yield index, item, items, f"{path}[{index}]"


def positions(value: Any, schema: dict, path: str = "") -> list[tuple[str, dict]]:
    """类型里没有 string 的位置与它的 schema，外层在前（server 解析、记 coerced 的先后）。"""
    return [found for _, item, sub, at in children(value, schema, path)
            for found in ([(at, sub)] if coercible(sub) else []) + positions(item, sub, at)]


def rewrite(value: Any, schema: dict, change: Callable[[str, Any, dict], Any], path: str = "") -> Any:
    """逐层（里层先）把有 schema 描述的每个位置换成 change(路径, 值, schema) 的返回，其余原样。"""
    changed = {key: change(at, rewrite(item, sub, change, at), sub) for key, item, sub, at in children(value, schema, path)}
    if isinstance(value, dict):
        return {key: changed.get(key, item) for key, item in value.items()}
    if isinstance(value, list):
        return [changed.get(index, item) for index, item in enumerate(value)]
    return value


def as_strings(arguments: dict, schema: dict, deep: bool) -> tuple[dict, list[str]]:
    """把类型里没有 string 的参数换成 JSON 字符串，连同 server 应当记下的 coerced：deep 为假只换顶层参数（Codex 的
    传法），为真逐层都换。"""
    def encode(at: str, value: Any, sub: dict) -> Any:
        return json.dumps(value, ensure_ascii=False) if coercible(sub) and (deep or at in arguments) else value
    return rewrite(arguments, schema, encode), [at for at, _ in positions(arguments, schema) if deep or at in arguments]


def put(arguments: dict, schema: dict, path: str, new: Any) -> dict:
    """arguments 里 path 处换成 new，其余原样。"""
    return rewrite(arguments, schema, lambda at, value, _: new if at == path else value)


def missing(value: Any, schema: dict, path: str = "") -> list[str]:
    """schema 里描述了、value 里没给的参数路径（逐层）。"""
    properties = schema.get("properties") if isinstance(value, dict) else None
    absent = [f"{path}.{key}" if path else key for key in properties or {} if key not in value]
    return absent + [gap for _, item, sub, at in children(value, schema, path) for gap in missing(item, sub, at)]


def refused_as_before(arguments: dict, schema: dict) -> str:
    """改之前的报错：直接按原 schema 校验原样的参数，jsonschema.validate 报的那一条。"""
    with pytest.raises(jsonschema.ValidationError) as refused:
        jsonschema.validate(arguments, schema)
    return refused.value.message


def session(version: str, log_dir: Path, calls: list[tuple[str, dict]]) -> tuple[dict, list, list, list, str]:
    """起一个 server 子进程依次调用，握手时报 Codex 的 clientInfo；返回工具、结果、发到 HTTP 面的请求、运行日志与 stderr。"""
    api, stderr = FACES[version][0](), log_dir.with_suffix(".stderr")
    try:
        with stderr.open("w") as errlog:
            tools, results = v02.run_session(api, log_dir, calls, version, client=CODEX, errlog=errlog)
    finally:
        api.close()
    return tools, results, api.requests, v02.log_lines(log_dir), stderr.read_text()


@pytest.mark.parametrize("version", FACES)
def test_the_examples_give_every_tool_and_every_parameter_of_the_face(version):
    """工具表里新加的工具或参数先让这里失败：在 EXAMPLES 里给出有效参数，下面的正例、反例就自动带上它。"""
    face = server.face_for(version)
    assert set(FACES[version][1]) == set(face.tools)
    for name, (_, schema) in face.tools.items():
        jsonschema.validate(example(version, name), schema)
        assert missing(example(version, name), schema) == [], name


@pytest.mark.parametrize("version", FACES)
def test_arguments_sent_as_json_strings_reach_the_http_face_byte_for_byte_as_native_ones(version, tmp_path):
    face = server.face_for(version)
    native = [(name, example(version, name)) for name in face.tools]
    runs = {variant: session(version, tmp_path / variant, [
        (name, as_strings(arguments, face.tools[name][1], deep=variant == "deep")[0] if variant != "native" else arguments)
        for name, arguments in native]) for variant in ("native", "top", "deep")}
    tools, results, requests, lines, _ = runs["native"]
    # 写入都走到了 commit（prepare 被拒的话几遍会一样少，比不出差别）：读一个请求，写两个。
    assert not any(result.is_error for result in results) and all(line["coerced"] == [] for line in lines)
    # FakeApi 将 whoami 单独记在身份自检清单里，不在 requests；连接查询没有可转换参数。
    assert len(requests) == sum(1 if name in face.reads else 2 for name in face.tools if name != "world_get_connection")
    for variant in ("top", "deep"):
        _, got, sent, logged, _ = runs[variant]
        assert [request["raw"] for request in sent] == [request["raw"] for request in requests], variant
        for (name, _), actual, expected in zip(native, got, results):
            assert actual.is_error == expected.is_error
            if name == "world_get_connection":
                # 每次重新查身份时生成观测时刻，不能要求不同运行的时钟逐字相同。
                actual_body, expected_body = json.loads(actual.content[0].text), json.loads(expected.content[0].text)
                assert actual_body.pop("checked_at") and expected_body.pop("checked_at")
                assert actual_body == expected_body, variant
            else:
                assert actual.content[0].text == expected.content[0].text, variant
        assert [line["arguments"] for line in logged] == [arguments for _, arguments in native]
        assert [line["coerced"] for line in logged] == [
            as_strings(arguments, face.tools[name][1], deep=variant == "deep")[1] for name, arguments in native]
    # 生成器不能空转：逐层那一遍里得有里层的路径。
    assert any("." in path for line in runs["deep"][3] for path in line["coerced"])
    for _, _, _, logged, stderr in runs.values():
        assert all(line["client"] == CLIENT for line in logged)
        assert stderr.count("tkos-world-mcp: first tool call from codex-mcp-client 0.0.0-test.") == 1
    # schema 没改：声明仍只收对象或 null。
    declared = {name: tool.input_schema["properties"]["declaration"]["type"] for name, tool in tools.items()
                if "declaration" in tool.input_schema["properties"]}
    assert set(declared) == set(face.tools) - set(face.reads) | ({"world_prepare_record"} & set(face.tools))
    assert all(kind == ["object", "null"] for kind in declared.values())


@pytest.mark.parametrize("version", FACES)
def test_strings_that_are_not_json_of_an_allowed_type_are_refused_as_before(version, tmp_path):
    face = server.face_for(version)
    calls = []
    for name, (_, schema) in face.tools.items():
        arguments = example(version, name)
        for at, sub in positions(arguments, schema):
            calls += [(name, put(arguments, schema, at, bad)) for bad in UNPARSEABLE + [
                sample for kind, sample in OF_TYPE.items() if kind not in kinds(sub)]]
    assert {name for name, _ in calls} == {name for name, (_, schema) in face.tools.items()
                                           if positions(example(version, name), schema)}
    _, results, requests, lines, _ = session(version, tmp_path / "refused", calls)
    assert requests == []
    assert [json.loads(result.content[0].text) for result in results] == [
        {"error": {"code": "INVALID_ARGUMENTS", "message": refused_as_before(arguments, face.tools[name][1]),
                   "client": CLIENT}} for name, arguments in calls]
    assert [(line["arguments"], line["coerced"], line["status"], line["error_code"]) for line in lines] == [
        (arguments, [], None, "INVALID_ARGUMENTS") for _, arguments in calls]


def test_a_client_that_does_not_report_client_info_is_logged_as_null(tmp_path, capsys):
    """mcp 2.2.0 新协议的请求信封里 clientInfo 是可选的，client_params 可能为 None：运行日志与 INVALID_ARGUMENTS 的
    client 记 null，stderr 照样只在第一次调用时打一行。"""
    ctx = SimpleNamespace(session=SimpleNamespace(client_params=None))
    refused = types.CallToolRequestParams(name="world_get_object", arguments={"object_id": v01.OBJ, "version": "x"})

    async def main():
        async with httpx.AsyncClient(base_url="http://world.test",
                                     transport=httpx.MockTransport(lambda request: httpx.Response(500))) as http:
            tools = server.WorldTools(http, server.RunLog(tmp_path, server.FACE), server.FACE)
            return [await tools.call_tool(ctx, refused) for _ in range(2)]

    results = anyio.run(main)
    assert [json.loads(result.content[0].text)["error"]["client"] for result in results] == [None, None]
    lines = [json.loads(line) for line in next(tmp_path.iterdir()).read_text().splitlines()]
    assert [(line["client"], line["coerced"]) for line in lines] == [(None, []), (None, [])]
    assert capsys.readouterr().err.count("first tool call from a client that did not report clientInfo") == 1
