"""skills/tkos-world：在对话框里输入 /tkos-world 加一句话、经 MCP 用本体回答与记一件事的 skill。

不连数据库：钉住 skill 的名字与触发说明、写引用时版本取修订序号，以及 SKILL.md 里给 Agent 照抄的外部事件模板（记一件事与更正）
逐段过 MCP 工具的参数 schema、写入模型与写入声明，skill 与契约不会悄悄走样。skill 随 wheel 在 scope 升级之前就装到
同事机器上（契约 0.3 第 1.6 节），所以模板两版（0.2、0.3）都要过；0.3 的状态清单与升级时的对照（upgraded_from 怎样
向人说明）按 0.3 登记与对照表逐条核对（#175）。

插件里的 world-ask（plugins/world/skills/world-ask）从这个 skill 搬来问答与记事的部分，11/20 老技能下线前两份并存：
共有的检查用 skill 夹具两份都过；办门、连接这些两边写法不同的，各自另写。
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
SKILL = ROOT / "skills" / "tkos-world" / "SKILL.md"
PLUGIN_SKILL = ROOT / "plugins" / "world" / "skills" / "world-ask" / "SKILL.md"
_TEMPLATE = re.compile(r"<!-- validate: (\w+) -->\s*```json\n(.*?)\n```", re.S)
REGISTRIES = {version: json.loads((ROOT / f"docs/contracts/world-registry-{version}.json").read_text())
              for version in ("0.2", "0.3")}


@pytest.fixture(params=[SKILL, PLUGIN_SKILL], ids=["tkos-world", "world-ask"])
def skill(request) -> Path:
    return request.param


def _names(version: str, object_type: str) -> list[str]:
    return [state["display_name"] for state in REGISTRIES[version]["lifecycles"][object_type]["states"]]


def test_skill_frontmatter_names_the_skill():
    head = SKILL.read_text(encoding="utf-8").split("---")[1]
    assert re.search(r"^name: tkos-world$", head, re.M)
    assert re.search(r"^description: \S.{40,}$", head, re.M) and "/tkos-world" in head
    assert "tkos.world/0.2 或 0.3" in head


@pytest.mark.parametrize("version", ["0.2", "0.3"])
def test_record_event_templates_are_valid_agent_writes(skill, version):
    pytest.importorskip("mcp")
    from tkos_world_mcp import tools_v02, tools_v03

    tools = {"0.2": tools_v02, "0.3": tools_v03}[version].TOOLS
    models = {"0.2": world_v02_models, "0.3": world_v03_models}[version]
    params_model = {"0.2": world_v02_models.WorldV02RecordEventParams,
                    "0.3": world_v03_models.WorldV03RecordEventParams}[version]
    templates = [(kind, json.loads(body)) for kind, body in _TEMPLATE.findall(skill.read_text(encoding="utf-8"))]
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


def test_ref_sentence_takes_the_revision_number(skill):
    """引用的版本取 business.version（修订序号），不取并发版本 object_version；两者为什么会不等、读投影怎样给，
    见 test_world_daily_skill.py 的 test_refs_take_the_revision_number_not_the_concurrency_version。"""
    text = skill.read_text(encoding="utf-8")
    lines = [line for line in text.splitlines() if "引用写成" in line]
    assert lines and all("@<version>" in line for line in lines)
    assert "@<object_version>" not in text


def test_skill_names_the_0_3_states_and_explains_each_mapped_state(skill):
    """0.3 的状态清单照 0.3 登记（没有已交付、调整中）；对照表（契约 0.3 第 1.3 节）改了的每一格，upgraded_from 的
    说明里都有一行写明类型与「0.2 状态 → 0.3 状态」；版本从读回的哪里看，确认完成不在 Agent 面上。"""
    text = skill.read_text(encoding="utf-8")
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


def test_skill_tells_what_a_contract_version_mismatch_means():
    """升级之后还按 0.2 声明的写入被拒（契约 0.3 第 1.2、1.6 节）：skill 不重试，告诉用户重启或改成 auto。"""
    text = SKILL.read_text(encoding="utf-8")
    line, = [line for line in text.splitlines() if "PROTOCOL_WRITE_DISABLED" in line]
    assert all(code in line for code in ("PROTOCOL_BINDING_CONFLICT", "PROTOCOL_NOT_SUPPORTED"))
    assert "不要重试" in line and "`auto`" in line and "重启" in line


# 「为什么」要逐层答到的层，照取上下文 Markdown「为什么」一节的节名：主干自 Mission 向上，公司级长期目标是沿 goal_ref
# 多取的一跳（world_v03_context._HOPS）。
LAYERS = ("Mission", "周期目标", "长期目标", "公司级长期目标", "责任单元", "战略", "公司")


def test_skill_answers_why_layer_by_layer_up_to_the_company(skill):
    """问「为什么」按主干逐层答、一路引到公司（研究报告 2026-10-15 第 1.6 节：模型默认只用最近两三层解释，公司级长期目标、
    战略、公司三层 0/60；按层点名的变体 c 每层都引到，新口径 112/114 过门，E&O DRI 五段整读无硬凑）。这一步紧跟「先一句
    结论」，后面的编号顺延；层名与顺序照登记 spine 的显示名，公司级长期目标插在长期目标之后。"""
    text = skill.read_text(encoding="utf-8")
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


def test_skill_finds_events_across_objects_only_on_the_0_3_face():
    """跨对象查事件用 world_find_events（#201，ADR-0012）：锁版契约之外的读，只在 0.3 的面上，0.2 的面没有，按单个对象
    仍用 world_get_events。skill 点到的工具都在 0.3 的面上，「查事件」一节点到的参数都在 world_find_events 的 schema 里，
    会议是外部事件的类别；cites 只看一层，筛选与它是「且」，所以这一查只给 cites，带上 category 会筛掉更正。"""
    pytest.importorskip("mcp")
    from tkos_world_mcp import tools_v02, tools_v03

    text = SKILL.read_text(encoding="utf-8")
    assert set(re.findall(r"`(world_\w+)`", text)) <= set(tools_v03.TOOLS)
    assert "world_find_events" in tools_v03.TOOLS and "world_find_events" not in tools_v02.TOOLS
    section = text.split("\n## 查事件\n")[1].split("\n## ")[0]
    properties = tools_v03.TOOLS["world_find_events"][1]["properties"]
    for name in ("category", "occurred_from", "occurred_to", "q", "subject", "cites", "cursor"):
        assert f"`{name}`" in section and name in properties, name
    assert "`meeting`" in section and "meeting" in world_v03_models.EVENT_CATEGORIES
    for phrase in ("锁版契约之外", "只在 0.3 的面上", "0.2 的面没有", "仍用 `world_get_events`", "带时区", "只看一层",
                   "只给 `cites`"):
        assert phrase in section, phrase


def test_skill_asks_the_person_and_records_only_on_an_explicit_confirmation():
    """门、建对象、指派、委托由本人定（ADR-0014、ADR-0016，#217）：一人一枚人凭证，skill 找门、讲清内容、问本人；本人在
    这一轮明说确认，才用 tkos-gate 加 --confirmed（本人的原话）去记；还是 Agent 凭证的，退回到代记或本人模式。命令与
    tkos-gate 的子命令、参数、钉版本的写法一致；禁止项都在：不认旧话、不批量、定时运行不记、不进自动放行、原话一字
    不改、不碰凭证。"""
    from tkos_world_gate import cli as gate

    text = SKILL.read_text(encoding="utf-8")
    section = text.split("\n## 门、建对象、指派：问本人，确认后去记\n")[1].split("\n## ")[0]
    commands = set(re.findall(r"`tkos-gate ([a-z-]+) ", section))
    assert commands == {"commit", "confirm", "confirm-review", "create", "assign", "delegate", "revoke-delegation",
                        # 第三批（#217）：Strategy 的一轮、标记核心战役、Task 的三道门、确认完成、重开、取消
                        "open-round", "agree", "mark-core", "confirm-plan", "confirm-change", "confirm-checkpoint",
                        "complete", "reopen", "cancel"}
    choices = gate.parser()._subparsers._group_actions[0].choices
    assert commands <= set(choices)
    for name in commands:
        options = {option for action in choices[name]._actions for option in action.option_strings}
        assert "--confirmed" in options, name
        if name in ("commit", "confirm", "confirm-review"):
            assert {"--for", "--record"} <= options, name
    for phrase in ("`world_pending_gates`", "`business.version`", "不写 `object_version`", "`--from-snapshot`",
                   "`--return --note <理由>`", "python -m tkos_world_gate", '--confirmed "<原话>"', "一字不改",
                   "--for <本人主体 id> --record", "这是 Agent 的凭证", "Mission 的 Owner 只有所属周期目标的 DRI 能指派",
                   "在这一轮明说", "都不算", "一句确认只做一件事", "「定时运行」", "自动放行", "不改写、不概括",
                   "ADR-0015", "ADR-0016"):
        assert phrase in section, phrase
    assert "--confirmed" in text.split("\n## 找到对象\n")[0]  # 开头的表把这几件事指到这一节


# ----------------------------------------------------------------------------- 只属于插件 world-ask 的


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


# 老技能能用、插件连接上没有的写工具：world-ask 在「做不了的事」里点名它们，告诉本人这条连接办不了。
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
