"""Langfuse 生产数据的每日汇总与满 30 天删除（scripts/langfuse_daily/）。不连网：客户端换成假的，记下收到的参数与调用。"""
from __future__ import annotations

import http.client
import importlib.util
import json
import sys
import urllib.parse
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HERE = ROOT / "scripts" / "langfuse_daily"
sys.path.insert(0, str(HERE))  # 两个脚本 import 同目录的 lf_common，同在主机上 python /job/code/daily.py 时一样

import lf_common  # noqa: E402


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"langfuse_daily_{name}", HERE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclass 要在 sys.modules 里找到模块
    spec.loader.exec_module(module)
    return module


daily, expire = _load("daily"), _load("expire")

SG = lf_common.TZ
USER, SESSION, PRINCIPAL, NAME, BODY = ("scope-x/u-secret-user", "sess-secret", "p-secret-principal",
                                        "某某的 Claude Code-secret", "BODY-secret-正文")


def at(day: date, hour: int, minute: int = 0, second: int = 0, ms: int = 0) -> str:
    """Langfuse 交回的样子：UTC，毫秒，Z 结尾。"""
    moment = datetime(day.year, day.month, day.day, hour, minute, second, ms * 1000, tzinfo=SG)
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def node(trace: str, node_id: str, start: str, *, root: bool = False, kind: str = "SPAN", name: str = "x",
         environment: str = "production", level: str = "DEFAULT", status_message: str | None = None,
         metadata: dict | None = None, tags: tuple[str, ...] = (), latency: float | None = None,
         end: str | None = None) -> dict:
    return {"id": node_id, "traceId": trace, "startTime": start, "endTime": end, "type": kind, "name": name,
            "level": level, "statusMessage": status_message, "environment": environment,
            "metadata": {"principal": PRINCIPAL, "principal_name": NAME, "resourceAttributes.service.name": "x",
                         **(metadata or {})},
            "latency": latency, "isRootObservation": root, "parentObservationId": f"parent-of-{node_id}",
            "userId": USER, "sessionId": SESSION, "tags": list(tags), "traceName": name, "release": None,
            # fields 不带 io 时服务端不会交回正文；这里照样放着，核脚本不会把它们抄出去
            "input": BODY, "output": BODY}


TRACE_FILTER = {"type": "stringOptions", "column": "traceId", "operator": "any of"}


class FakeLangfuse:
    """节点：带 filter 的按其中的 trace id 交回（同真实接口，只认核过的那种写法），不带的不按参数筛（脚本得自己再筛一遍）。
    分数：按逗号分隔的 traceId 交回，不带 fields=subject 时同真实接口一样没有 subject。
    DELETE 依次交回 statuses 里的状态码（是异常就抛），用完了都是 200。钥匙所属的项目是 projects。"""

    def __init__(self, nodes=(), statuses=(), scores=(), projects=(lf_common.PRODUCTION,)):
        self.nodes, self.statuses, self.score_items = list(nodes), list(statuses), list(scores)
        self.project_names = list(projects)
        self.queries: list[dict] = []
        self.score_queries: list[dict] = []
        self.deleted: list[list[str]] = []

    def observations(self, **params):
        self.queries.append(params)
        if "filter" not in params:
            return iter(self.nodes)
        [condition] = json.loads(params["filter"])
        wanted = set(condition.pop("value"))
        assert condition == TRACE_FILTER
        return iter([item for item in self.nodes if item["traceId"] in wanted])

    def projects(self):
        return [{"id": f"id-{name}", "name": name} for name in self.project_names]

    def scores(self, **params):
        self.score_queries.append(params)
        wanted = set(params["traceId"].split(","))
        return iter([item if params.get("fields") == "subject" else {k: v for k, v in item.items() if k != "subject"}
                     for item in self.score_items
                     if (item["subject"].get("traceId") or item["subject"]["id"]) in wanted])

    def delete_traces(self, ids):
        self.deleted.append(list(ids))
        status = self.statuses.pop(0) if self.statuses else 200
        if isinstance(status, BaseException):
            raise status
        return status, {"message": "Traces deleted"}


DAY = date(2026, 11, 18)
NEXT, PREV = DAY + timedelta(days=1), DAY - timedelta(days=1)
NOW = datetime(2026, 11, 19, 6, 0, tzinfo=SG)
PLUGIN = ("path:plugin", "world-plugin/0.12.7")
TOOL_TAGS = ("path:plugin", "tkos.world/0.3", "channel:remote", "client:world-plugin")


def tool(trace: str, start: str, name: str, *, client: dict | None = None, **kwargs) -> dict:
    client = {"client.name": "world-plugin", "client.version": "0.12.7"} if client is None else client
    metadata = {**client, **kwargs.pop("metadata", {})}
    return node(trace, f"{trace}-root", start, root=True, kind="TOOL", name=name, tags=TOOL_TAGS,
                metadata=metadata, **kwargs)


def direct(trace: str, start: str, name: str, *, caller: str | None, route: str, **kwargs) -> dict:
    metadata = {"route": route, "status": 200, "sample_rate": 0.02, **kwargs.pop("metadata", {})}
    return node(trace, f"{trace}-root", start, root=True, name=name, tags=(caller,) if caller else (),
                metadata=metadata, **kwargs)


def day_nodes() -> list[dict]:
    get_object = "GET /v1/world/objects/{object_id}"
    context_route = "POST /v1/world/objects/{object_id}/context"
    return [
        # 插件读：4 次，一次空读，两次失败（一次有错误码、一次没拿到答复），一次 latency 缺了用起止算
        tool("t-p1", at(DAY, 10), "world_get_object", latency=0.1),
        node("t-p1", "t-p1-hop", at(DAY, 10, 0, 0, 5), name=f"转发 {get_object}"),
        node("t-p1", "t-p1-req", at(DAY, 10, 0, 0, 6), name=get_object,
             metadata={"empty": True, "returned": 0, "route": "/v1/world/objects/{object_id}", "sample_rate": 1}),
        tool("t-p2", at(DAY, 11), "world_get_object", latency=0.3, level="ERROR", status_message="OBJECT_NOT_FOUND",
             metadata={"status": 404, "error_code": "OBJECT_NOT_FOUND"}),
        tool("t-p3", at(DAY, 12), "world_get_object", latency=None, end=at(DAY, 12, 0, 0, 200), level="ERROR"),
        tool("t-p4", at(DAY, 13), "world_get_object", latency=0.4),
        # 插件写：两个回执（同一个回执在两个节点上只算一个）；客户端没报版本
        tool("t-w1", at(DAY, 14), "world_record_event", client={"client.name": "world-plugin"}, latency=0.5),
        node("t-w1", "t-w1-tx1", at(DAY, 14, 0, 1), name="事务 1 · 回执", metadata={"receipt_id": "r-1"}),
        node("t-w1", "t-w1-req", at(DAY, 14, 0, 1), name="POST /v1/actions", metadata={"receipt_id": "r-1"}),
        node("t-w1", "t-w1-tx2", at(DAY, 14, 0, 2), name="事务 2 · 回执", metadata={"receipt_id": "r-2"}),
        # 插件取上下文：成功的才算
        tool("t-c1", at(DAY, 15), "world_get_context", latency=1.0),
        tool("t-c2", at(DAY, 15, 30), "world_get_context", latency=2.0, level="ERROR", status_message="SERVICE_BUSY"),
        # 直调：天枢 3 次，失败的码从 metadata 的 error_code、再从 status 取
        direct("t-d1", at(DAY, 9), get_object, caller="caller:tianshu", route="/v1/world/objects/{object_id}",
               latency=0.05, metadata={"client": "tianshu-client/1.0", "empty": False}),
        direct("t-d2", at(DAY, 9, 5), get_object, caller="caller:tianshu", route="/v1/world/objects/{object_id}",
               latency=0.06, level="ERROR", metadata={"client": "tianshu-client/1.0", "status": 404,
                                                      "error_code": "OBJECT_NOT_FOUND"}),
        direct("t-d3", at(DAY, 9, 10), get_object, caller="caller:tianshu", route="/v1/world/objects/{object_id}",
               latency=0.07, level="ERROR", metadata={"client": "tianshu-client/1.0", "status": 500}),
        # 直调取上下文（人，没有 User-Agent）、认证没过的（没有 caller tag）、运维自家流量
        direct("t-h1", at(DAY, 16), context_route, caller="caller:human", route="/v1/world/objects/{object_id}/context",
               latency=0.8, metadata={"sample_rate": 1}),
        direct("t-a1", at(DAY, 17), "GET /v1/world/roster", caller=None, route="/v1/world/roster", latency=0.01,
               level="ERROR", status_message="UNAUTHENTICATED", metadata={"status": 401}),
        direct("t-o1", at(DAY, 18), "GET /v1/world/roster", caller="caller:ops", route="/v1/world/roster",
               latency=0.02, metadata={"sample_rate": 1}),
        # 根在当天最后十秒、子节点跨过午夜：子节点的空读也算进当天
        tool("t-late", at(DAY, 23, 59, 50), "world_list_objects", latency=20.0),
        node("t-late", "t-late-req", at(NEXT, 0, 0, 5), name="GET /v1/world/objects", metadata={"empty": True}),
        # 根在次日（多取的那一小时里）：算次日的
        tool("t-next", at(NEXT, 0, 20), "world_list_objects", latency=0.1),
        # 根在前一天、子节点落进当天：算前一天的
        tool("t-prev", at(PREV, 23, 59, 59), "world_list_objects", latency=0.1),
        node("t-prev", "t-prev-req", at(DAY, 0, 0, 1), name="GET /v1/world/objects", metadata={"empty": True}),
        # 别的环境不算
        node("t-bf", "t-bf-root", at(DAY, 10), root=True, name="写入·快照", environment="rule-scores-backfill",
             latency=0.1),
    ]


def run_daily(tmp_path: Path, nodes: list[dict], *argv: str, now: datetime = NOW) -> tuple[int, FakeLangfuse]:
    fake = FakeLangfuse(nodes)
    return daily.main(["--data", str(tmp_path), *argv], client=fake, now=now), fake


def lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_daily_groups_calls_by_caller_client_and_operation_with_their_counts(tmp_path):
    code, _ = run_daily(tmp_path, day_nodes())
    assert code == 0
    [row] = lines(tmp_path / "summary-2026-11.jsonl")
    assert row["day"] == "2026-11-18" and row["environment"] == "production"
    assert row["traces"] == 14
    assert row["read_sample_rates"] == [0.02, 1]
    groups = {(g["caller"], g["client"], g["operation"]): g for g in row["groups"]}
    assert set(groups) == {
        (*PLUGIN, "world_get_object"), ("path:plugin", "world-plugin", "world_record_event"),
        (*PLUGIN, "world_get_context"), (*PLUGIN, "world_list_objects"),
        ("caller:tianshu", "tianshu-client/1.0", "GET /v1/world/objects/{object_id}"),
        ("caller:human", None, "POST /v1/world/objects/{object_id}/context"),
        (None, None, "GET /v1/world/roster"), ("caller:ops", None, "GET /v1/world/roster"),
    }
    reads = groups[(*PLUGIN, "world_get_object")]
    assert reads["calls"] == 4 and reads["empty_reads"] == 1 and reads["receipts"] == 0
    assert reads["failures"] == {"NO_RESPONSE": 1, "OBJECT_NOT_FOUND": 1}
    assert reads["latency_ms"] == {"p50": 200.0, "p95": 400.0}  # 100、200（起止算的）、300、400 的最近秩
    assert groups[("path:plugin", "world-plugin", "world_record_event")]["receipts"] == 2
    context = groups[(*PLUGIN, "world_get_context")]
    assert context["calls"] == 2 and context["context_fetches"] == 1 and context["failures"] == {"SERVICE_BUSY": 1}
    assert groups[("caller:human", None, "POST /v1/world/objects/{object_id}/context")]["context_fetches"] == 1
    tianshu = groups[("caller:tianshu", "tianshu-client/1.0", "GET /v1/world/objects/{object_id}")]
    assert tianshu["failures"] == {"HTTP_500": 1, "OBJECT_NOT_FOUND": 1} and tianshu["latency_ms"]["p95"] == 70.0
    assert groups[(None, None, "GET /v1/world/roster")]["failures"] == {"UNAUTHENTICATED": 1}
    # 跨午夜的那条算当天、带上次日子节点的空读；次日开头的、前一天开头的都不在
    listed = groups[(*PLUGIN, "world_list_objects")]
    assert listed["calls"] == 1 and listed["empty_reads"] == 1 and listed["latency_ms"]["p50"] == 20000.0


def test_daily_asks_production_metadata_without_io_for_the_day_plus_one_hour(tmp_path):
    _, fake = run_daily(tmp_path, [])
    assert fake.queries == [{"environment": "production", "fromStartTime": "2026-11-17T16:00:00Z",
                             "toStartTime": "2026-11-18T17:00:00Z", "fields": "core,basic,trace_context,metrics,metadata"}]
    assert "io" not in fake.queries[0]["fields"].split(",")


def test_daily_output_carries_no_identity_trace_ids_or_bodies(tmp_path):
    nodes = day_nodes()
    run_daily(tmp_path, nodes)
    text = (tmp_path / "summary-2026-11.jsonl").read_text(encoding="utf-8")
    for secret in (USER, SESSION, PRINCIPAL, NAME, BODY, *{item["traceId"] for item in nodes},
                   *{item["id"] for item in nodes}):
        assert secret not in text
    [row] = lines(tmp_path / "summary-2026-11.jsonl")
    assert set(row) == {"day", "timezone", "environment", "from", "to", "generated_at", "traces", "nodes",
                        "read_sample_rates", "groups"}
    assert all(set(group) == {"caller", "client", "operation", "calls", "failures", "latency_ms", "empty_reads",
                              "context_fetches", "receipts"} for group in row["groups"])


def test_daily_rerun_replaces_the_day_and_keeps_other_days_in_order(tmp_path):
    run_daily(tmp_path, day_nodes())
    run_daily(tmp_path, [], "--from", str(PREV), "--to", str(PREV))
    run_daily(tmp_path, [tool("t-again", at(DAY, 10), "world_get_roster", latency=0.1)])
    rows = lines(tmp_path / "summary-2026-11.jsonl")
    assert [row["day"] for row in rows] == ["2026-11-17", "2026-11-18"]
    assert rows[0]["traces"] == 0 and rows[0]["groups"] == []  # 没有 trace 的日子也有一行
    assert rows[1]["traces"] == 1 and rows[1]["groups"][0]["operation"] == "world_get_roster"


def test_daily_refuses_unfinished_days_and_days_inside_the_deletion_range(tmp_path):
    now = datetime(2026, 12, 20, 0, 30, tzinfo=SG)
    for argv in ([], ["--from", "2026-11-20", "--to", "2026-11-21"]):
        with pytest.raises(SystemExit) as refused:
            run_daily(tmp_path, day_nodes(), *argv, now=now)
        assert refused.value.code != 0
    assert list(tmp_path.iterdir()) == []
    # 11/21 0 点不早于现在减 30 天、12/19 的次日 1 点已过：都能补
    code, fake = run_daily(tmp_path, [], "--from", "2026-11-21", "--to", "2026-12-19", now=datetime(2026, 12, 20, 1, 0, tzinfo=SG))
    assert code == 0 and len(fake.queries) == 29
    assert len(lines(tmp_path / "summary-2026-11.jsonl")) == 10 and len(lines(tmp_path / "summary-2026-12.jsonl")) == 19


EXPIRE_NOW = datetime(2026, 12, 12, 3, 0, tzinfo=SG)  # 阈值 11/12 03:00（新加坡）
D11, D12 = date(2026, 11, 11), date(2026, 11, 12)


def root(trace: str, start: str, environment: str = "production") -> dict:
    return node(trace, f"{trace}-{environment}", start, root=True, environment=environment)


def summarized(data: Path, nodes: list[dict], *days: date) -> None:
    """daily.py 拿这些节点（Langfuse 里那时有的）给这几天各写一行汇总。"""
    for day in days:
        daily.write_row(data, daily.summarize(nodes, day, EXPIRE_NOW))


def score(trace: str, environment: str = "production", *, on_node: bool = False) -> dict:
    """v3 scores 带 fields=subject 交回的样子：trace 级的 subject 是 trace，节点级的另带 traceId。"""
    subject = ({"kind": "observation", "id": f"{trace}-node", "traceId": trace} if on_node
               else {"kind": "trace", "id": trace})
    return {"id": f"score-{trace}-{environment}", "name": "x", "value": 1, "environment": environment,
            "subject": subject}


def run_expire(tmp_path: Path, nodes: list[dict], *argv: str, statuses=(), scores=()) -> tuple[int, FakeLangfuse]:
    fake = FakeLangfuse(nodes, statuses, scores)
    return expire.main(["--data", str(tmp_path), *argv], client=fake, now=EXPIRE_NOW), fake


def test_expire_plans_only_whitelisted_traces_older_than_the_threshold_and_deletes_nothing(tmp_path, capsys):
    nodes = [
        root("old-1", at(D11, 20, 28, 53)), root("old-2", at(D12, 2)),
        node("old-1", "old-1-child", at(D11, 20, 29)),                       # 子节点不是根
        root("new-1", at(D12, 3, 0, 1)),                                     # 晚于阈值（服务端没筛也不算）
        root("backfill-1", at(D11, 10), "rule-scores-backfill"),
        root("sample-1", at(D11, 9), "eval-round1"),                         # 样本不删
        root("mixed-1", at(D11, 21)), root("mixed-1", at(D11, 21), "eval-round1"),  # 混了样本的整条留
    ]
    summarized(tmp_path, nodes, D11, D12)
    code, fake = run_expire(tmp_path, nodes)
    assert code == 0 and fake.deleted == []
    roots_query, members_query = fake.queries
    assert roots_query == {"isRootObservation": "true", "toStartTime": "2026-11-11T19:00:00Z", "fields": "core,basic"}
    # 候选的全部节点：按 trace id，不给时间范围、不按环境筛
    assert {**members_query, "filter": json.loads(members_query["filter"])} == {
        "fields": "core,basic", "filter": [{**TRACE_FILTER, "value": ["backfill-1", "old-1", "old-2"]}]}
    assert fake.score_queries == [{"traceId": "backfill-1,old-1,old-2", "fields": "subject"}]
    report = json.loads(capsys.readouterr().out)
    assert report["project"] == "tkos-prod-world-ontology"
    assert report["delete"] == {"traces": 3, "by_environment": {
        "production": {"traces": 2, "earliest": "2026-11-11T12:28:53Z", "latest": "2026-11-11T18:00:00Z"},
        "rule-scores-backfill": {"traces": 1, "earliest": "2026-11-11T02:00:00Z", "latest": "2026-11-11T02:00:00Z"}}}
    assert report["keep"]["traces"] == 2
    assert report["keep"]["by_reason"]["root_environment"]["traces"] == 2
    assert report["keep"]["by_reason"]["root_environment"]["by_environment"]["eval-round1"]["traces"] == 2
    assert report["production_days"] == {"2026-11-11": 1, "2026-11-12": 1} and report["uncovered_days"] == []
    assert report["batches"] == 1
    assert not list(tmp_path.glob("deleted-*"))
    # 命令行放宽不了：没有环境、项目、时刻这几个参数
    for widening in (["--environment", "eval-round1"], ["--project", "x"], ["--now", "2027-01-01"]):
        with pytest.raises(SystemExit):
            run_expire(tmp_path, nodes, "--apply", *widening)


def test_expire_and_daily_take_no_abbreviated_options(tmp_path):
    nodes = [root("old-1", at(D11, 20))]
    summarized(tmp_path, nodes, D11)
    with pytest.raises(SystemExit) as refused:
        run_expire(tmp_path, nodes, "--app")
    assert refused.value.code == 2 and not list(tmp_path.glob("deleted-*"))
    with pytest.raises(SystemExit) as refused:
        run_daily(tmp_path, [], "--fr", str(PREV))
    assert refused.value.code == 2


def test_expire_apply_deletes_in_batches_of_100_and_logs_each_batch(tmp_path):
    olds = [root(f"old-{n:03d}", at(D11, 1, n // 60, n % 60)) for n in range(205)]
    summarized(tmp_path, olds, D11)
    code, fake = run_expire(tmp_path, [*olds, root("sample-1", at(D11, 9), "eval-round1")], "--apply")
    assert code == 0
    assert [len(json.loads(query["filter"])[0]["value"]) for query in fake.queries[1:]] == [100, 100, 5]
    assert [len(query["traceId"].split(",")) for query in fake.score_queries] == [100, 100, 5]
    assert [len(batch) for batch in fake.deleted] == [100, 100, 5]
    assert {trace for batch in fake.deleted for trace in batch} == {item["traceId"] for item in olds}
    [record] = lines(tmp_path / "deleted-2026-12.jsonl")
    assert record["traces"] == 205 and record["complete"] is True and record["threshold"] == "2026-11-11T19:00:00Z"
    assert record["by_environment"]["production"]["traces"] == 205
    assert [(batch["traces"], batch["status"]) for batch in record["batches"]] == [(100, 200), (100, 200), (5, 200)]
    assert record["batches"][0]["body"] == {"message": "Traces deleted"}


@pytest.mark.parametrize(("case", "nodes", "scores", "reason"), [
    # 早于阈值的根在 production，同一个 trace 后来又有一个 eval-round1 的根
    ("new eval root", [root("t", at(D11, 20)), root("t", at(D12, 4), "eval-round1")], [], "node_or_score_environment"),
    # X-Request-ID 被当 trace id：同一个 id 在阈值以后又有 production 的根
    ("reused id", [root("t", at(D11, 20)), root("t", at(D12, 5))], [], "newer_node"),
    ("late child", [root("t", at(D11, 20)), node("t", "t-child", at(D12, 3))], [], "newer_node"),  # 正好在阈值上
    ("child elsewhere", [root("t", at(D11, 20)), node("t", "t-child", at(D11, 20, 1), environment="eval-round1")], [],
     "node_or_score_environment"),
    ("trace score elsewhere", [root("t", at(D11, 20))], [score("t", "eval-round1")], "node_or_score_environment"),
    ("node score elsewhere", [root("t", at(D11, 20))], [score("t", "eval-round1", on_node=True)],
     "node_or_score_environment"),
])
def test_expire_keeps_a_trace_unless_all_its_nodes_and_scores_are_whitelisted_and_older(tmp_path, capsys, case,
                                                                                       nodes, scores, reason):
    plain = [root("plain", at(D11, 21)), node("plain", "plain-child", at(D11, 21, 1), environment="rule-scores-backfill")]
    summarized(tmp_path, [*nodes, *plain], D11)
    code, fake = run_expire(tmp_path, [*nodes, *plain], "--apply", scores=[*scores, score("plain", on_node=True)])
    assert code == 0 and fake.deleted == [["plain"]], case
    keep = json.loads(capsys.readouterr().out.split("\ndeleted ")[0])["keep"]
    assert keep["traces"] == 1 and keep["by_reason"][reason]["traces"] == 1, case


def test_expire_skips_roots_without_a_usable_trace_id(tmp_path, capsys):
    """空的、不是字符串的、带逗号的（分数按逗号拼成一批去取，它会被拆开）都不进删除列表。"""
    nodes = [root("plain", at(D11, 21)), {**root("x", at(D11, 20)), "traceId": None}, {**root("y", at(D11, 20)), "traceId": ""},
             {**root("z", at(D11, 20)), "traceId": "a,b"}]
    summarized(tmp_path, nodes, D11)
    code, fake = run_expire(tmp_path, nodes, "--apply")
    assert code == 0 and fake.deleted == [["plain"]]
    report = json.loads(capsys.readouterr().out.split("\ndeleted ")[0])
    assert report["delete"]["traces"] == 1 and report["keep"]["traces"] == 0


def test_expire_deletes_nothing_when_the_trace_filter_comes_back_without_the_roots(tmp_path):
    """按 traceId 取节点却没取回候选自己的根（比如 filter 没生效、交回空）：当成没取全，抛错，一条不删。"""
    class EmptyFilter(FakeLangfuse):
        def observations(self, **params):
            return iter([]) if "filter" in params else super().observations(**params)

    fake = EmptyFilter([root("old-1", at(D11, 20))])
    summarized(tmp_path, fake.nodes, D11)
    with pytest.raises(RuntimeError, match="没取全"):
        expire.main(["--data", str(tmp_path), "--apply"], client=fake, now=EXPIRE_NOW)
    assert fake.deleted == [] and not list(tmp_path.glob("deleted-*"))


def test_expire_stops_at_the_first_failed_batch_and_still_logs(tmp_path):
    olds = [root(f"old-{n:03d}", at(D11, 1, n // 60, n % 60)) for n in range(250)]
    summarized(tmp_path, olds, D11)
    code, fake = run_expire(tmp_path, olds, "--apply", statuses=(200, 500))
    assert code == expire.DELETE_FAILED and len(fake.deleted) == 2
    [record] = lines(tmp_path / "deleted-2026-12.jsonl")
    assert record["complete"] is False and [batch["status"] for batch in record["batches"]] == [200, 500]


def test_expire_logs_and_stops_when_a_delete_raises(tmp_path, capsys):
    olds = [root(f"old-{n:03d}", at(D11, 1, n // 60, n % 60)) for n in range(250)]
    summarized(tmp_path, olds, D11)
    code, fake = run_expire(tmp_path, olds, "--apply", statuses=(200, http.client.IncompleteRead(b"par")))
    assert code == expire.DELETE_FAILED and len(fake.deleted) == 2
    [record] = lines(tmp_path / "deleted-2026-12.jsonl")
    assert record["complete"] is False
    assert [(batch["status"], batch["body"]) for batch in record["batches"]] == [
        (200, {"message": "Traces deleted"}), (None, "IncompleteRead: IncompleteRead(3 bytes read)")]
    assert "deleted 100/250" in capsys.readouterr().out


def test_expire_fetches_and_deletes_nothing_when_the_key_belongs_to_another_project(tmp_path):
    nodes = [root("old-1", at(D11, 20))]
    summarized(tmp_path, nodes, D11)
    for projects in (["tkos-test-world-ontology"], [], [lf_common.PRODUCTION, "tkos-agent"]):
        fake = FakeLangfuse(nodes, projects=projects)
        for argv in ([], ["--apply"]):
            assert expire.main(["--data", str(tmp_path), *argv], client=fake, now=EXPIRE_NOW) == expire.WRONG_PROJECT
        assert fake.queries == [] and fake.score_queries == [] and fake.deleted == []
    assert not list(tmp_path.glob("deleted-*"))


def test_daily_fetches_and_writes_nothing_when_the_key_belongs_to_another_project(tmp_path):
    for projects in (["tkos-test-world-ontology"], [], [lf_common.PRODUCTION, "tkos-agent"]):
        fake = FakeLangfuse([], projects=projects)
        assert daily.main(["--data", str(tmp_path / "data")], client=fake, now=NOW) == lf_common.WRONG_PROJECT
        assert fake.queries == []
    assert list(tmp_path.iterdir()) == []


def test_expire_refuses_when_a_day_has_no_summary_or_fewer_traces_than_it_would_delete(tmp_path, capsys):
    nodes = [root("old-1", at(D11, 20)), root("old-2", at(D12, 1)), root("old-3", at(D12, 2))]
    summarized(tmp_path, nodes[1:2], D12)  # 汇总 11/12 时只有 old-2（比如 old-3 晚到）；11/11 没有汇总
    for argv in ([], ["--apply"]):
        code, fake = run_expire(tmp_path, nodes, *argv)
        assert code == expire.UNCOVERED and fake.deleted == []
        assert json.loads(capsys.readouterr().out)["uncovered_days"] == [
            {"day": "2026-11-11", "reason": "missing_row", "summary_traces": None, "delete_traces": 1},
            {"day": "2026-11-12", "reason": "fewer_traces", "summary_traces": 1, "delete_traces": 2}]
    summarized(tmp_path, [], D11)  # 有那一行但是 0 条，也不算覆盖
    code, fake = run_expire(tmp_path, nodes, "--apply")
    assert code == expire.UNCOVERED and fake.deleted == []
    assert json.loads(capsys.readouterr().out)["uncovered_days"][0] == {
        "day": "2026-11-11", "reason": "fewer_traces", "summary_traces": 0, "delete_traces": 1}
    assert not list(tmp_path.glob("deleted-*"))
    summarized(tmp_path, nodes, D11, D12)  # 补齐了就删
    code, fake = run_expire(tmp_path, nodes, "--apply")
    assert code == 0 and fake.deleted == [["old-1", "old-2", "old-3"]]
    # 只有补建环境要删时不看汇总
    code, fake = run_expire(tmp_path / "empty", [root("backfill-1", at(D11, 10), "rule-scores-backfill")], "--apply")
    assert code == 0 and fake.deleted == [["backfill-1"]]


class Wire:
    """替掉 urllib.request.urlopen：记下请求的路径与查询参数，依次交回 answers 里的答复体（都是 200）。"""

    def __init__(self, monkeypatch, tmp_path, answers):
        for kind in ("public", "secret"):
            (tmp_path / f"{lf_common.PRODUCTION}.{kind}-key").write_text(f"{kind}-key\n", encoding="utf-8")
        monkeypatch.setattr(lf_common, "KEYS", tmp_path)
        monkeypatch.setattr(lf_common.urllib.request, "urlopen", self.urlopen)
        self.answers, self.sent = list(answers), []

    def urlopen(self, request, timeout):
        url = urllib.parse.urlsplit(request.full_url)
        self.sent.append((request.get_method(), url.path, dict(urllib.parse.parse_qsl(url.query))))
        body = json.dumps(self.answers.pop(0)).encode()

        class Answer:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return body
        return Answer()


def test_client_pages_v3_scores_by_100_until_there_is_no_cursor(monkeypatch, tmp_path):
    wire = Wire(monkeypatch, tmp_path, [{"data": [score("a")], "meta": {"cursor": "c2"}}, {"data": [score("b")], "meta": {}}])
    got = list(lf_common.Client().scores(traceId="a,b", fields="subject"))
    assert [item["subject"]["id"] for item in got] == ["a", "b"]
    assert wire.sent == [("GET", "/api/public/v3/scores", {"limit": "100", "traceId": "a,b", "fields": "subject"}),
                         ("GET", "/api/public/v3/scores", {"limit": "100", "traceId": "a,b", "fields": "subject",
                                                           "cursor": "c2"})]


def test_client_asks_which_project_the_key_belongs_to(monkeypatch, tmp_path):
    wire = Wire(monkeypatch, tmp_path, [{"data": [{"id": "p1", "name": lf_common.PRODUCTION}]}])
    assert lf_common.Client().projects() == [{"id": "p1", "name": lf_common.PRODUCTION}]
    assert wire.sent == [("GET", "/api/public/projects", {})]


def test_retention_is_thirty_days():
    assert lf_common.RETENTION == timedelta(days=30)
