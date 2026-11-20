#!/usr/bin/env python3
"""冷问题回归的取材层：按题调 world 的远程 MCP，判 world 有没有把标准出处交给 Agent，挂进 Langfuse 的实验运行。

默认只出计划：列出这次要跑哪些题、各走什么工具，不调 MCP、不写 Langfuse。加 --apply 才跑：

1. 经远程 MCP（<world>/app/mcp）用 --token-file 里的 Bearer 逐题调「Agent 会走的工具」，参数原样，取上下文另带题目
   作 question。一次一题、串行，不重试。取上下文每调一次 gov_world_context_packs 多一行：凭证用只读运维主体
   ops-verify，规则分的 later_read 把它排除（rule_scores.py --exclude-readers）。
2. 每题判两项，结果先写本机 DIR/<label>.jsonl（600），再写 Langfuse：
   - cold_hit：标准出处的键都在 Agent 收到的返回里。判据和工具节点的 read_refs、read_event_ids 同一份口径
     （tkos_world_mcp.read_content._content：带着内容回来的才算，只以引用形式出现的不算）。取上下文例外：MCP 只把
     Markdown、六问覆盖与按原因、按类计的裁剪条数交给 Agent（server._shown），上下文包本身不交，_content 用不上；
     这里按渲染器给每一条内容写的标记认（块、快照、多取一跳的小标题，事件行与带入问题的处置行，组件行，「谁负责」里
     逐层的对象，都锚在行首），
     和 _content 认的是同一批条目，测试按渲染器（world_v03_context）的真实输出核。
   - cold_covered：只对取上下文的题，问的那一问 coverage.<问>.answered。
   「没定过」的题另看返回里有没有当前对象那道门（absent_gate）的事件行：有就是门后来记了、题目作废，记进
   gate_recorded，cold_hit 判没命中，stdout 的 void 列出这些题，要在 picked.jsonl 里改成 ARCHIVED 再跑 sync.py。门事件
   记下 30 天以后就出了近期窗口，这里看不到了：起草时 draft.py --picked 按事实另核一遍。
   没命中的键各记一个原因：trimmed（取上下文的返回里同类条目有被裁的，附按原因的条数；MCP 只给条数，不给是哪几条，
   所以是「可能被裁」）、other_version（同一对象的别的版本带着内容回来了：题目起草之后对象改过）、more_pages
   （查事件有下一页，这里不翻页）、absent（都不是）、error（工具报错）。拿不到的不另调 HTTP。
3. Langfuse：数据集 world-cold-questions 的实验运行，run 名就是 --label（同名的 run 归进同一个实验）。这台是 v4
   events_only（4.77.0，11/19 实测）：老的 dataset run 接口答 404，实验只能经 SDK 5 的 run_experiment 挂上。
   - 环境：SDK 把实验的节点定成 sdk-experiment（EXPERIMENT_ENV，不在 30 天删除名单里）；分数用客户端的环境，
     客户端也设成它，两边一致。
   - tag eval-cold、run:<label>、type:<题型> 与 trace 名「冷问题·<题型>」：根节点 experiment-item-run 是 SDK 在
     run_experiment 里建的，task 里打的管不到它（11/19 测试项目实测 tags 为空）。所以按题型分批调 run_experiment，
     每批外面包一层 propagate_attributes，根节点建的时候就带上；后几批沿用第一批的 experiment_id，仍是同一个实验。
   - 分数 cold_hit、cold_covered（BOOLEAN）由 evaluator 写，绑 sync.py 建的同名打分配置（configId）；配置不在就不绑。
   trace 只放题目、命中的键、没命中的原因、字数、耗时，不放返回的正文。

--items FILE 改用本机挑定的题（sync.py 的同一份文件），只跑、只写本机结果，不连 Langfuse：先在隔离栈或只读试跑用。
数据集里只跑 ACTIVE 且稳的题；--all 连不稳的也跑。钥匙只从 ~/.tkos/langfuse/ 的文件读，凭证只从 --token-file 读，都不打印。

用法（仓库根目录）：

    uv run python scripts/cold_questions/run.py --world https://world.example.com --token-file F --label L --out DIR
    uv run python scripts/cold_questions/run.py ... --apply
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cold

from memory_service_runtime.governed import world_v03_registry
from tkos_world_mcp.read_content import COMPONENT, REF, _content

EXPERIMENT = "world-cold-questions"
# SDK 给实验节点定死的环境（langfuse._client.constants.LANGFUSE_SDK_EXPERIMENT_ENVIRONMENT，测试守着一致）
EXPERIMENT_ENV = "sdk-experiment"
_TICKED = re.compile(r"`([^`]+)`")
# 取上下文 Markdown 里事件条目的标记（world_v03_context._event_text）：行首是「- <发生时刻> 」，紧跟的第一个「（事件 `」就是
# 这一条；生命周期、原事件、来源事件只以引用出现，带的是别的标点，不算。锚在行首，正文里抄来的同样字样不算。
_EVENT_LINE = re.compile(r"^- \d{4}-\d\d-\d\dT[^ ]+ [^`]*?（事件 `event:([0-9a-f-]{36})`，")
# 带入问题的处置行（_carried_text）：「处置：<处置>（事件 `event:<id>`，」，_content 把处置事件算读到。
_DISPOSED_LINE = re.compile(r"^处置：[^`]*（事件 `event:([0-9a-f-]{36})`，")
# 组件行（_component_text）：「- <类型> `<组件引用>`」，后面是「：正文」或行尾。「凭什么」的逐层清单与六问指引里的组件
# 只以引用出现（冒号在引用之前），不算。
_COMPONENT_LINE = re.compile(r"^\s*- [^`：]+ `([^`]+)`(?:：|$)")
# 「谁负责」逐层清单里的对象（_who_text）：_content 把包里一层的对象（带 ref 与标题）算读到。投影项同样写《标题》与引用，
# 但后面没有「责任人」，_content 不算。
_WHO_LINE = re.compile(r"》 `([^`]+)` 责任人（")
# 带入的有效长期目标只给表头与定义类块的引用，_content 不算读到（read_content 的 long_term_goals），这里同样跳过。
_NOT_CONTENT_HEADINGS = ("### 有效的长期目标",)
# 事件行里「<所在那一层的类型> <种类·取值>」那一段（_event_text；种类的中文名可能带空格，如「Task 计划确认」）；当前对象的
# 类型取「谁负责」的那一行（_who_text）。
_EVENT_LABEL = re.compile(r"^- \d{4}-\d\d-\d\dT[^ ]+ (.+?)（事件 `event:([0-9a-f-]{36})`，")
_CURRENT = re.compile(r"^- 当前对象 (.+?)《")


def markdown_content(markdown: str) -> tuple[set[str], set[str]]:
    """取上下文交给 Agent 的 Markdown 里带着内容回来的引用与事件，认法见模块说明。"""
    refs: set[str] = set()
    events: set[str] = set()
    for line in markdown.splitlines():
        if line.startswith(("### ", "#### ")) and not line.startswith(_NOT_CONTENT_HEADINGS):
            # 小标题里的块、快照、对象引用；带入问题的标题是组件引用，_content 不算
            refs.update(token for token in _TICKED.findall(line) if REF.fullmatch(token)
                        and not token.startswith("event:") and not COMPONENT.fullmatch(token))
            continue
        event = _EVENT_LINE.match(line) or _DISPOSED_LINE.match(line)
        component, who = _COMPONENT_LINE.match(line), _WHO_LINE.search(line) if line.startswith("- ") else None
        if event:
            events.add(event.group(1))
        elif component and COMPONENT.fullmatch(component.group(1)):
            refs.add(component.group(1))
        elif who and REF.fullmatch(who.group(1)):
            refs.add(who.group(1))
    return refs, events


def gate_events(markdown: str, gate: str) -> list[str]:
    """取上下文 Markdown 里当前对象的这道门的事件 id：事件行的类型是当前对象的类型，种类是这道门（带不带取值都算）。"""
    outcomes = {item["id"]: item["display_name"]
                for item in world_v03_registry.registry()["event_attribute_values"]["outcome"]}
    name = cold.gate_kinds()[gate]
    spec = next(item for item in world_v03_registry.registry()["event_kinds"] if item["kind"] == gate)
    lines = markdown.splitlines()
    current = next((match.group(1) for line in lines if (match := _CURRENT.match(line))), None)
    labels = {f"{current} {label}" for label in (name, *(f"{name}·{outcomes[outcome]}" for outcome in spec["outcomes"]))}
    return [match.group(2) for line in lines if (match := _EVENT_LABEL.match(line)) and match.group(1) in labels]


def delivered(tool: str, body: Any) -> tuple[set[str], set[str]]:
    if tool in cold.CONTEXT_TOOLS:
        markdown = body.get("markdown") if isinstance(body, dict) else None
        return markdown_content(markdown) if isinstance(markdown, str) else (set(), set())
    return _content(body, REF, COMPONENT)


def _kinds(key: str) -> set[str]:
    """一个键在 plan.trimmed 里可能的类（取上下文 _shown 按类计裁剪条数）。"""
    if key.startswith("event:"):
        return {"event"}
    return {"block"} if "#" in key else {"snapshot", "hop"}


def judge(question: dict[str, Any], *, text: str, is_error: bool, elapsed_ms: int) -> dict[str, Any]:
    """一道题的取材层结果：这一行写进本机结果文件、作 trace 的 output，也是两项分数的依据。不含返回的正文。"""
    source, keys = question["input"], question["expected_output"]["keys"]
    tool, ask = source["tool"], cold.KINDS[source["type"]].ask
    try:
        body = json.loads(text)
    except ValueError:
        body = None
    error = body.get("error") if isinstance(body, dict) else None
    gate = question["expected_output"].get("absent_gate")
    row: dict[str, Any] = {"id": question["id"], "type": source["type"], "tool": tool, "chars": len(text),
                           "elapsed_ms": elapsed_ms, "error_code": None, "hit_keys": [], "missing": [],
                           "covered": None, "trimmed": None, "gate_recorded": None}
    if is_error or error is not None or body is None:
        row["error_code"] = (error or {}).get("code") if isinstance(error, dict) else "NOT_JSON"
        row["missing"] = [{"key": key, "why": "error"} for key in keys]
        row["hit"] = False
        return row
    refs, events = delivered(tool, body)
    trimmed = ((body.get("budget") or {}).get("trimmed") or {}) if tool in cold.CONTEXT_TOOLS else {}
    for key in keys:
        if (key[len("event:"):] in events) if key.startswith("event:") else key in refs:
            row["hit_keys"].append(key)
            continue
        row["missing"].append(_why(key, refs, trimmed, body))
    if gate is not None:
        markdown = body.get("markdown") if isinstance(body, dict) else None
        row["gate_recorded"] = gate_events(markdown, gate) if isinstance(markdown, str) else []
    row["hit"] = not row["missing"] and not row["gate_recorded"]
    if tool in cold.CONTEXT_TOOLS:
        row["trimmed"] = trimmed
        if ask:
            row["covered"] = bool(((body.get("coverage") or {}).get(ask) or {}).get("answered"))
    return row


def _why(key: str, refs: set[str], trimmed: dict[str, Any], body: Any) -> dict[str, Any]:
    # 先看换了版本：同一处的别的版本带着内容回来了，这个键就不是被裁掉的（上下文包里每个对象只有一个版本）
    parts = cold.split_ref(key)
    if parts:
        others = sorted(ref for ref in refs if (split := cold.split_ref(ref)) and split[0] == parts[0]
                        and split[2] == parts[2] and split[1] != parts[1])
        if others:
            return {"key": key, "why": "other_version", "delivered": others}
    cut = {reason: counts[kind] for reason, counts in trimmed.items() if isinstance(counts, dict)
           for kind in _kinds(key) if counts.get(kind)}
    if cut:
        return {"key": key, "why": "trimmed", "trimmed": cut}
    if isinstance(body, dict) and body.get("next_cursor"):
        return {"key": key, "why": "more_pages"}
    return {"key": key, "why": "absent"}


def arguments(question: dict[str, Any]) -> dict[str, Any]:
    """调工具的参数：题目里的原样；取上下文另带题目作 question（本人改了措辞也跟着改）。"""
    source = question["input"]
    args = dict(source["arguments"])
    if source["tool"] in cold.CONTEXT_TOOLS:
        args["question"] = source["question"]
    return args


async def ask_world(world: str, token: str, questions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """经远程 MCP 逐题调一次工具，交回 judge 的结果。一个 MCP 会话、串行。"""
    import httpx2
    from mcp import ClientSession, types
    from mcp.client.streamable_http import streamable_http_client

    rows = []
    client = types.Implementation(name="tkos-cold-questions", version="1")
    async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=120) as http, \
            streamable_http_client(f"{world.rstrip('/')}/app/mcp", http_client=http) as (read, write), \
            ClientSession(read, write, client_info=client) as session:
        await session.initialize()
        for question in questions:
            started = time.monotonic()
            result = await session.call_tool(question["input"]["tool"], arguments(question))
            elapsed = round((time.monotonic() - started) * 1000)
            text = next((part.text for part in result.content if isinstance(part, types.TextContent)), "")
            rows.append(judge(question, text=text, is_error=bool(result.is_error), elapsed_ms=elapsed))
    return rows


def chosen(questions: Iterable[dict[str, Any]], include_unstable: bool) -> list[dict[str, Any]]:
    return [question for question in questions if question["status"] == "ACTIVE"
            and (include_unstable or question["metadata"]["stable"])]


def _dataset_items(langfuse: Any) -> list[Any]:
    return list(langfuse.get_dataset(cold.DATASET).items)


def _as_question(item: Any) -> dict[str, Any]:
    status = getattr(item.status, "value", item.status)
    return cold.item({"id": item.id, "status": status, "input": item.input, "expected_output": item.expected_output,
                      "metadata": item.metadata})


def evaluators(configs: dict[str, str]) -> list[Callable[..., Any]]:
    """两项分数的 evaluator；configs 是打分配置名 → id（sync.py 建的），绑上 configId。函数名就是 Langfuse 里
    evaluator 节点的名字。"""
    from langfuse import Evaluation

    def cold_hit(*, output: dict[str, Any], **_: Any) -> Any:
        comment = "全部命中" if output["hit"] else "；".join(f"{item['key']} {item['why']}" for item in output["missing"])
        if output.get("gate_recorded"):
            comment = "门已记过、题目作废：" + "、".join(f"event:{event}" for event in output["gate_recorded"]) \
                + ("；" + comment if output["missing"] else "")
        return Evaluation(name="cold_hit", value=bool(output["hit"]), data_type="BOOLEAN",
                          comment=(f"{output['error_code']}：" if output["error_code"] else "") + comment,
                          config_id=configs.get("cold_hit"))

    def cold_covered(*, output: dict[str, Any], **_: Any) -> Any:
        if output["covered"] is None:
            return []
        return Evaluation(name="cold_covered", value=bool(output["covered"]), data_type="BOOLEAN",
                          config_id=configs.get("cold_covered"))
    return [cold_hit, cold_covered]


def score_configs(langfuse: Any) -> dict[str, str]:
    """生效的打分配置名 → id，只取 cold_hit、cold_covered；分页取全。"""
    found, page = {}, 1
    while True:
        batch = langfuse.api.score_configs.get(page=page, limit=100)
        found.update({config.name: config.id for config in batch.data
                      if not config.is_archived and config.name in {"cold_hit", "cold_covered"}})
        if page >= batch.meta.total_pages:
            return found
        page += 1


def publish(langfuse: Any, items: list[Any], rows: dict[str, dict[str, Any]], label: str, configs: dict[str, str],
            run_experiment: Callable[..., Any] | None = None) -> list[Any]:
    """把已经跑完的结果挂进实验运行：task 只交回本机算好的那一行，不再调 world。按题型分批，每批的 tag 与 trace 名
    包在 run_experiment 外面（见模块说明第 3 条）；交回各批的结果。"""
    from langfuse import propagate_attributes

    run = run_experiment or langfuse.run_experiment
    batches: dict[str, list[Any]] = {}
    for item in items:
        if item.id in rows:
            batches.setdefault(rows[item.id]["type"], []).append(item)
    results, experiment_id = [], None
    for kind in (name for name in cold.KINDS if name in batches):
        with propagate_attributes(tags=["eval-cold", f"run:{label}", f"type:{kind}"],
                                  trace_name=f"冷问题·{cold.KINDS[kind].display}"):
            result = run(name=EXPERIMENT, run_name=label, description="冷问题回归·取材层（world 有没有把出处交给 Agent）",
                         data=batches[kind], task=lambda *, item, **_: rows[item.id], evaluators=evaluators(configs),
                         max_concurrency=1, metadata={"layer": "retrieval", "label": label}, experiment_id=experiment_id)
        experiment_id = experiment_id or getattr(result, "experiment_id", None)
        results.append(result)
    return results


def _client(project: str) -> Any:
    """钥匙作参数交给客户端，不写进进程的环境变量。"""
    from langfuse import Langfuse

    public, secret = cold.langfuse_keys(project)
    return Langfuse(public_key=public, secret_key=secret, base_url=cold.HOST, environment=EXPERIMENT_ENV, timeout=30)


def main(argv: list[str] | None = None) -> int:
    import anyio

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--world", required=True, help="world 的对外地址，例如 https://world.example.com")
    parser.add_argument("--token-file", type=Path, required=True, help="只读运维主体 ops-verify 的凭证文件")
    parser.add_argument("--label", required=True, help="run 名，例如 20261119.1-before、weekly-20261127")
    parser.add_argument("--out", type=Path, required=True, help="本机结果目录（700）：写 <label>.jsonl（600）")
    parser.add_argument("--items", type=Path, help="改用本机挑定的题（JSONL），不连 Langfuse")
    parser.add_argument("--all", action="store_true", help="连不稳的题也跑")
    parser.add_argument("--project", default=cold.PROJECT, help=f"Langfuse 项目，默认 {cold.PROJECT}")
    parser.add_argument("--apply", action="store_true", help="真的调 MCP、写结果与 Langfuse（先看计划）")
    parser.add_argument("--publish-existing", action="store_true",
                        help="本机已有 <label>.jsonl、上次写 Langfuse 失败时用：不调 MCP，只把这份结果挂进实验运行")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", args.label):
        parser.error("--label 只用字母、数字与 . _ -")
    langfuse = None
    if args.items:
        lines = [json.loads(line) for line in args.items.read_text(encoding="utf-8").splitlines() if line.strip()]
        questions = chosen((cold.item(line) for line in lines if line.get("pick", True)), args.all)
        items: list[Any] = []
    else:
        langfuse = _client(args.project)
        items = _dataset_items(langfuse)
        questions = chosen((_as_question(item) for item in items), args.all)
    plan = {"label": args.label, "questions": len(questions), "source": str(args.items) if args.items else
            f"{args.project}/{cold.DATASET}", "by_tool": {}}
    for question in questions:
        plan["by_tool"][question["input"]["tool"]] = plan["by_tool"].get(question["input"]["tool"], 0) + 1
    print(json.dumps(plan, ensure_ascii=False))
    if not args.apply:
        print("plan only; add --apply to call the MCP and write results")
        return 0
    out = cold.private_dir(args.out)
    target = out / f"{args.label}.jsonl"
    if args.publish_existing:
        if langfuse is None or not target.exists():
            parser.error("--publish-existing 要从数据集取题，且本机已有这个 label 的结果")
        rows = [json.loads(line) for line in target.read_text(encoding="utf-8").splitlines() if line.strip()]
    elif target.exists():
        parser.error(f"{target} 已经有了：同一个 label 只跑一次；上次没写进 Langfuse 的用 --publish-existing 补")
    else:
        token = args.token_file.read_text(encoding="utf-8").strip()
        rows = anyio.run(ask_world, args.world, token, questions)
        cold.write_private(target, "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows))
    summary = {"hit": sum(row["hit"] for row in rows), "total": len(rows),
               "covered": sum(bool(row["covered"]) for row in rows),
               "context_questions": sum(row["covered"] is not None for row in rows),
               "errors": sum(row["error_code"] is not None for row in rows),
               "void": [row["id"] for row in rows if row.get("gate_recorded")], "out": str(target)}
    print(json.dumps(summary, ensure_ascii=False))
    if summary["void"]:
        print("void：这几道「没定过」的题门已经记了，在 picked.jsonl 里改成 ARCHIVED、再跑 sync.py（先看计划，--apply 才写）")
    if langfuse is not None:
        configs = score_configs(langfuse)
        results = publish(langfuse, items, {row["id"]: row for row in rows}, args.label, configs)
        langfuse.flush()
        print(json.dumps({"experiment_id": next((getattr(result, "experiment_id", None) for result in results), None),
                          "experiment_url": next((getattr(result, "experiment_url", None) for result in results), None),
                          "batches": len(results), "score_configs": sorted(configs)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
