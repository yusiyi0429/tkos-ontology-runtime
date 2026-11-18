"""插件里的 world-ask（plugins/world/skills/world-ask）：经插件连接用本体回答与记一件事的技能。

不连数据库：钉住技能的名字与触发说明、写引用时版本取修订序号，以及 SKILL.md 里给 Agent 照抄的外部事件模板（记一件事与更正）
逐段过 MCP 工具的参数 schema、写入模型与写入声明，技能与契约不会悄悄走样；0.3 的状态清单与升级时的对照（upgraded_from 怎样
向人说明）按 0.3 登记与对照表逐条核对（#175）。

它从老技能 skills/tkos-world 搬来问答与记事的部分；老技能随 A13 从仓库删掉，只测老技能的用例一起删。
"""
from __future__ import annotations

import json
from pathlib import Path
import re

import jsonschema
import pytest

from memory_service_runtime.governed import world_v02_models, world_v03_models
from memory_service_runtime.governed.world_v03_lifecycle import STATE_MAP

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_SKILL = ROOT / "plugins" / "world" / "skills" / "world-ask" / "SKILL.md"
_TEMPLATE = re.compile(r"<!-- validate: (\w+) -->\s*```json\n(.*?)\n```", re.S)
REGISTRIES = {version: json.loads((ROOT / f"docs/contracts/world-registry-{version}.json").read_text())
              for version in ("0.2", "0.3")}


def _names(version: str, object_type: str) -> list[str]:
    return [state["display_name"] for state in REGISTRIES[version]["lifecycles"][object_type]["states"]]


@pytest.mark.parametrize("version", ["0.2", "0.3"])
def test_record_event_templates_are_valid_agent_writes(version):
    pytest.importorskip("mcp")
    from tkos_world_mcp import tools_v02, tools_v03

    tools = {"0.2": tools_v02, "0.3": tools_v03}[version].TOOLS
    models = {"0.2": world_v02_models, "0.3": world_v03_models}[version]
    params_model = {"0.2": world_v02_models.WorldV02RecordEventParams,
                    "0.3": world_v03_models.WorldV03RecordEventParams}[version]
    templates = [(kind, json.loads(body)) for kind, body in _TEMPLATE.findall(PLUGIN_SKILL.read_text(encoding="utf-8"))]
    assert [kind for kind, _ in templates] == ["record_event", "record_event"]
    categories = []
    for _, arguments in templates:
        assert "idempotency_key" not in arguments  # 由工具生成，只在重放时才给
        jsonschema.validate(arguments, tools["world_record_event"][1])
        params = params_model.model_validate(arguments)
        declaration = models.Declaration.model_validate(arguments["declaration"])
        assert declaration.human_acceptance.required is False and declaration.scene in arguments["subject_refs"]
        categories.append((params.category, params.supersedes_event_id is not None))
    assert categories == [("meeting", False), ("correction", True)]


def test_ref_sentence_takes_the_revision_number():
    """引用的版本取 business.version（修订序号），不取并发版本 object_version；两者为什么会不等、读投影怎样给，
    见 test_world_daily_skill.py 的 test_refs_take_the_revision_number_not_the_concurrency_version。"""
    text = PLUGIN_SKILL.read_text(encoding="utf-8")
    lines = [line for line in text.splitlines() if "引用写成" in line]
    assert lines and all("@<version>" in line for line in lines)
    assert "@<object_version>" not in text


def test_skill_names_the_0_3_states_and_explains_each_mapped_state():
    """0.3 的状态清单照 0.3 登记（没有已交付、调整中）；对照表（契约 0.3 第 1.3 节）改了的每一格，upgraded_from 的
    说明里都有一行写明类型与「0.2 状态 → 0.3 状态」；版本从读回的哪里看，确认完成不在 Agent 面上。"""
    text = PLUGIN_SKILL.read_text(encoding="utf-8")
    for object_type in ("Mission", "Task", "Activity"):
        names = _names("0.3", object_type)
        assert "、".join(names) in text and not {"已交付", "调整中"} & set(names)
    explained = [line for line in text.splitlines() if "→" in line]
    for (object_type, before), after in STATE_MAP.items():
        before_name = dict(zip((s["id"] for s in REGISTRIES["0.2"]["lifecycles"][object_type]["states"]),
                               _names("0.2", object_type)))[before]
        after_name = dict(zip((s["id"] for s in REGISTRIES["0.3"]["lifecycles"][object_type]["states"]),
                              _names("0.3", object_type)))[after]
        assert any(object_type in line and f"{before_name} → {after_name}" in line for line in explained), (
            object_type, before, after)
    assert "`upgraded_from`" in text and "`protocol.contract_version`" in text and "event:<upgraded_from.event_id>" in text
    assert "**确认完成**（0.3）" in text


# 「为什么」要逐层答到的层，照取上下文 Markdown「为什么」一节的节名：主干自 Mission 向上，公司级长期目标是沿 goal_ref
# 多取的一跳（world_v03_context._HOPS）。
LAYERS = ("Mission", "周期目标", "长期目标", "公司级长期目标", "责任单元", "战略", "公司")


def test_skill_answers_why_layer_by_layer_up_to_the_company():
    """问「为什么」按主干逐层答、一路引到公司（研究报告 2026-10-15 第 1.6 节：模型默认只用最近两三层解释，公司级长期目标、
    战略、公司三层 0/60；按层点名的变体 c 每层都引到，新口径 112/114 过门，E&O DRI 五段整读无硬凑）。这一步紧跟「先一句
    结论」，后面的编号顺延；层名与顺序照登记 spine 的显示名，公司级长期目标插在长期目标之后。"""
    text = PLUGIN_SKILL.read_text(encoding="utf-8")
    section = text.split("\n## 回答\n")[1].split("\n## ")[0]
    steps = re.findall(r"^(\d+)\. (.*)$", section, re.M)
    assert [int(number) for number, _ in steps] == list(range(1, 9))
    assert steps[1][1].startswith("先一句结论，再列要点")
    why = steps[2][1]
    assert why.startswith("问「为什么」时按主干逐层答：" + "、".join(LAYERS))
    registry = REGISTRIES["0.3"]
    names = {item["type"]: item["display_name"] for item in registry["objects"]}
    spine = [names[kind] for kind in registry["spine"][registry["spine"].index("Mission"):]]
    assert [layer for layer in LAYERS if layer != "公司级长期目标"] == spine
    assert LAYERS.index("公司级长期目标") == LAYERS.index("长期目标") + 1
    for phrase in ("每层至少一句", "定义类块或其中的组件", "Markdown「为什么」一节", "该层无定义", "显示为空的那个块",
                   "不要跳层", "最近两三层", "主线", "责任结构", "长期愿景或长期身份"):
        assert phrase in why, phrase


def _plugin_tools() -> dict:
    pytest.importorskip("mcp")
    from tkos_world_mcp import application
    from tkos_world_mcp.tools_v03 import FACE
    return application.face(FACE).tools


def _section(text: str, title: str) -> str:
    return text.split(f"\n## {title}\n")[1].split("\n## ")[0]


def test_plugin_skill_frontmatter_names_when_to_use_it():
    head = PLUGIN_SKILL.read_text(encoding="utf-8").split("---")[1]
    assert re.search(r"^name: world-ask$", head, re.M)
    for scene in ("公司战略", "Mission", "Task", "谁负责", "进展", "为什么做", "最近发生了什么"):
        assert scene in head, scene


# Agent 面（本机老 MCP）有、插件连接上没有的写工具：world-ask 在「做不了的事」里点名它们，告诉本人这条连接办不了。
NOT_ON_PLUGIN = {"world_revise_object", "world_raise_issue", "world_route_issue", "world_return_issue"}


def test_plugin_skill_names_only_tools_on_the_plugin_connection():
    """插件连接（/app/mcp）只开 0.3 的面，没有 0.2 的退路；找对象、查事件点到的参数都在它的 schema 里。
    唯一的例外是「做不了的事」里点名的、插件连接上没有的几件，见下一个用例。"""
    tools = _plugin_tools()
    text = PLUGIN_SKILL.read_text(encoding="utf-8")
    cannot = _section(text, "做不了的事")

    def named(part: str) -> set[str]:
        return set(re.findall(r"`(world_\w+)`", part))

    assert named(text.replace(cannot, "")) | (named(cannot) - NOT_ON_PLUGIN) <= set(tools)
    find = _section(text, "查事件")
    for name in ("category", "occurred_from", "occurred_to", "q", "subject", "cites", "cursor"):
        assert f"`{name}`" in find and name in tools["world_find_events"][1]["properties"], name
    for phrase in ("锁版契约之外", "仍用 `world_get_events`", "带时区", "只看一层", "只给 `cites`"):
        assert phrase in find, phrase
    for name in ("external_system", "external_id", "type", "period"):
        assert f"`{name}`" in _section(text, "找到对象") and name in tools["world_list_objects"][1]["properties"]
    assert "principal" in tools["world_pending_gates"][1]["properties"]
    assert "params" in tools["world_app_prepare_personal_action"][1]["properties"]


def test_plugin_skill_tells_the_person_which_tools_the_plugin_connection_lacks():
    """改草稿对象和提出、路由、退回问题，老技能的 Agent 面有，插件连接没有：技能如实告诉本人办不了，不换连接或凭证。
    哪天插件连接加上其中一件，这里变红，说明这一条要改。"""
    assert not NOT_ON_PLUGIN & set(_plugin_tools())
    cannot = _section(PLUGIN_SKILL.read_text(encoding="utf-8"), "做不了的事")
    line, = [line for line in cannot.splitlines() if "world_revise_object" in line]
    assert {name for name in NOT_ON_PLUGIN if f"`{name}`" in line} == NOT_ON_PLUGIN
    assert "插件连接上没有" in line and "如实告诉他这条连接办不了" in line and "不要改用别的连接或凭证" in line


def test_plugin_record_templates_pass_the_plugins_prepare_tool():
    tools = _plugin_tools()
    text = PLUGIN_SKILL.read_text(encoding="utf-8")
    for _, body in _TEMPLATE.findall(text):
        jsonschema.validate(json.loads(body), tools["world_prepare_record"][1])
    record = _section(text, "记一件事")
    assert "`world-record`" in record and "`world_prepare_record`" in record


def test_plugin_skill_hands_gates_to_world_personal_and_says_the_two_param_differences():
    """办门不再写 tkos-gate 命令：讲清那一件，交给 world-personal 逐项准备、确认、提交、读回。带候选承诺的候选直接放进
    params.payload，回应请求在 params.content.refs 加请求事件；禁止项照旧。"""
    from memory_service_runtime.governed.world_v03_models import WorldV03CommitParams

    text = PLUGIN_SKILL.read_text(encoding="utf-8")
    gates = _section(text, "门、建对象、指派、委托")
    assert "`world-personal`" in gates and "登记与撤销委托" in gates
    assert "`params.payload`" in gates and "payload" in WorldV03CommitParams.model_fields
    assert "`params.content.refs` 加 `event:<请求事件 id>`" in gates
    for phrase in ("`world_pending_gates`", "`business.version`", "不写 `object_version`",
                   "Mission 的 Owner 只有所属周期目标的 DRI 能指派", "在这一轮明说", "都不算", "一句确认只做一件事",
                   "「定时运行」", "自动放行", "不改写、不概括", "**确认完成**（0.3）"):
        assert phrase in gates, phrase
    assert "`world-personal`" in text.split("\n## 找到对象\n")[0]  # 开头的表把这几件事指到这一节


def test_plugin_skill_drops_the_local_client_paragraphs():
    """凭证、tkos-gate、契约版本配置和拿 daily.json 定身份，插件上都用不着；本人是谁用 world_get_connection。"""
    text = PLUGIN_SKILL.read_text(encoding="utf-8")
    for stale in ("tkos-gate", "--confirmed", "TKOS_WORLD_CONTRACT_VERSION", "daily.json", "agent.token",
                  "tkos-world MCP", "tkos_world_gate"):
        assert stale not in text, stale
    assert "`world_get_connection`" in _section(text, "找到对象")
