"""按 Codex 的计量量本人应用 /app/mcp 每个工具的字节数，列出所属组和用到它的插件技能（#25）。

用法（仓库根目录）：
    uv run python scripts/mcp_tool_budget.py

Codex 0.167 给 Agent Plugin 的 MCP 工具记账（codex-rs/core/src/mcp_tool_exposure.rs）：每个工具先转成模型看到的
定义，再整个序列化量字节，单个超过 8,000 的隐藏，其余按名字顺序累加，加上去超过 64,000 的隐藏，都不提示。
模型看到的定义由下面几处决定，codex_spec_bytes 照着算（rust-v0.167.0 逐处核过）：
- 说明后面接一句「This tool is part of plugin `world`.」（codex-mcp/src/rmcp_client.rs），再截到 1,000 字节
  （tools/src/mcp_tool.rs，按字符边界）；
- 参数 schema 先补齐类型（tools/src/json_schema.rs 的 sanitize_json_schema），再只留 JsonSchema 认得的键
  （json_schema/types.rs）：title、default、minimum、maxLength、pattern、format 这类都去掉；
- 去掉之后工具本身仍超过 8,000 字节的，参数换成空对象（tools/src/responses_api.rs）；
- 外面包一层命名空间 {type: namespace, name: mcp__world, description, tools: [{type: function, ...}]}，命名空间的
  说明是服务端 initialize 的 instructions，摊进每个工具（tools/handlers/mcp.rs）；/app/mcp 不带 instructions
  （tests/test_world_mcp_remote.py 守着），这里按空说明算。
两处没照搬：schema 超过 5,000 字节时 Codex 还会逐步压缩，没有引用的 $defs 会先删掉；这里都不做，量出来只会比
Codex 的大，不会小。2026-12-01 用本机 Codex 0.167 实测：62 个工具加一个补足字节的工具，这里算作 64,000 字节时
Codex 列出补足的那个，64,001 时隐藏它，逐字节对上。
"""
from __future__ import annotations

from collections import defaultdict
import json
from pathlib import Path
import re
import sys
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from world_mcp import toolsets  # noqa: E402
from world_mcp.application import face as application_face  # noqa: E402
from world_mcp.server import face_for  # noqa: E402

CODEX_TOTAL_BYTES = 64_000  # MAX_AGENT_PLUGIN_MCP_TOTAL_BYTES
CODEX_TOOL_BYTES = 8_000  # MAX_AGENT_PLUGIN_MCP_SPEC_BYTES，也是参数换成空对象的门槛
CODEX_DESCRIPTION_BYTES = 1_000  # MAX_MCP_TOOL_DESCRIPTION_BYTES
NAMESPACE = "mcp__world"
PLUGIN = "world"
SKILLS = REPO_ROOT / "plugins/world/skills"

_KINDS = ("string", "number", "boolean", "integer", "object", "array", "null")
_COMPOSITIONS = ("anyOf", "oneOf", "allOf")
_DEFINITIONS = ("$defs", "definitions")
_EMPTY_PARAMETERS = {"type": "object", "properties": {}, "additionalProperties": True}


def _dumps(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


def _truncated(text: str, limit: int) -> str:
    return text.encode()[:limit].decode("utf-8", "ignore")


def _sanitized(node: Any) -> Any:
    """sanitize_json_schema：布尔 schema 换成字符串，const 换成单值 enum，没写类型的按别的键补上类型，什么都认不出的
    清空成 {}；对象补 properties，数组补 items。"""
    if isinstance(node, bool):
        return {"type": "string"}
    if isinstance(node, list):
        return [_sanitized(item) for item in node]
    if not isinstance(node, dict):
        return node
    node = dict(node)
    if isinstance(node.get("properties"), dict):
        node["properties"] = {key: _sanitized(value) for key, value in node["properties"].items()}
    for key in ("items", "prefixItems", *_COMPOSITIONS):
        if key in node:
            node[key] = _sanitized(node[key])
    if "additionalProperties" in node and not isinstance(node["additionalProperties"], bool):
        node["additionalProperties"] = _sanitized(node["additionalProperties"])
    for table in _DEFINITIONS:
        if isinstance(node.get(table), dict):
            node[table] = {key: _sanitized(value) for key, value in node[table].items()}
        else:
            node.pop(table, None)
    if "const" in node:
        node["enum"] = [node.pop("const")]
    declared = node.get("type")
    kinds = [kind for kind in ([declared] if isinstance(declared, str) else declared if isinstance(declared, list) else [])
             if kind in _KINDS]
    if not kinds and ("$ref" in node or any(key in node for key in _COMPOSITIONS)):
        return node
    if not kinds:
        if any(key in node for key in ("properties", "required", "additionalProperties")):
            kinds = ["object"]
        elif "items" in node or "prefixItems" in node:
            kinds = ["array"]
        elif "enum" in node or "format" in node:
            kinds = ["string"]
        elif any(key in node for key in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf")):
            kinds = ["number"]
        else:
            return {}
    node["type"] = kinds[0] if len(kinds) == 1 else kinds
    if "object" in kinds and "properties" not in node:
        node["properties"] = {}
    if "array" in kinds and "items" not in node:
        node["items"] = {"type": "string"}
    return node


def _kept(node: dict[str, Any]) -> dict[str, Any]:
    """JsonSchema 认得的键（json_schema/types.rs）；值为 null 的和别的键都不序列化。"""
    kept: dict[str, Any] = {}
    for key in ("$ref", "type", "description", "encrypted", "enum", "minItems", "required"):
        if node.get(key) is not None:
            kept[key] = node[key]
    if node.get("items") is not None:
        kept["items"] = _kept(node["items"])
    for key in ("properties", *_DEFINITIONS):
        if node.get(key) is not None:
            kept[key] = {name: _kept(value) for name, value in node[key].items()}
    extra = node.get("additionalProperties")
    if extra is not None:
        kept["additionalProperties"] = extra if isinstance(extra, bool) else _kept(extra)
    for key in _COMPOSITIONS:
        if node.get(key) is not None:
            kept[key] = [_kept(value) for value in node[key]]
    return kept


def _with_plugin_note(description: str | None) -> str:
    """add_plugin_provenance_to_tool：说明后面接一句出自哪个插件，截断在这之后。"""
    note, text = f"This tool is part of plugin `{PLUGIN}`.", (description or "").strip()
    if not text:
        return note
    return f"{text} {note}" if text[-1] in ".!?" else f"{text}. {note}"


def codex_description_bytes(description: str | None) -> int:
    """模型看到的说明在截断前有多少字节：超过 CODEX_DESCRIPTION_BYTES 的部分 Codex 截掉，模型看不到（#30）。"""
    return len(_with_plugin_note(description).encode())


def codex_spec_bytes(name: str, description: str | None, schema: dict[str, Any]) -> int:
    """Codex 0.167 给一个 Agent Plugin 工具记的字节数（McpHandler::model_spec_bytes）。"""
    schema = dict(schema)
    if schema.get("properties") is None:
        schema["properties"] = {}
    tool = {"name": name, "description": _truncated(_with_plugin_note(description), CODEX_DESCRIPTION_BYTES),
            "strict": False, "parameters": _kept(_sanitized(schema))}
    if len(_dumps(tool)) > CODEX_TOOL_BYTES:
        tool["parameters"] = _EMPTY_PARAMETERS
    return len(_dumps({"type": "namespace", "name": NAMESPACE, "description": "",
                       "tools": [{"type": "function", **tool}]}))


def visible(sizes: dict[str, int]) -> list[str]:
    """Codex 按名字顺序记账后留下的工具：单个超过 8,000 的、累加超过 64,000 的都隐藏，后面小的还能放进去。"""
    shown, total = [], 0
    for name in sorted(sizes):
        if sizes[name] <= CODEX_TOOL_BYTES and total + sizes[name] <= CODEX_TOTAL_BYTES:
            shown.append(name)
            total += sizes[name]
    return shown


def skills_by_tool(names: set[str]) -> dict[str, list[str]]:
    """插件技能（SKILL.md 与 references）里逐字提到的工具名。"""
    used: dict[str, set[str]] = defaultdict(set)
    for path in SKILLS.glob("*/**/*.md"):
        skill = path.relative_to(SKILLS).parts[0]
        for name in set(re.findall(r"\bworld_[a-z_]+\b", path.read_text(encoding="utf-8"))) & names:
            used[name].add(skill)
    return {name: sorted(skills) for name, skills in used.items()}


def main() -> None:
    face = application_face(face_for("world/0.3"))
    sizes = {name: codex_spec_bytes(name, description, schema) for name, (description, schema) in face.tools.items()}
    skills = skills_by_tool(set(face.tools))
    default = toolsets.selected(face, toolsets.parse("default")).tools
    print("| 工具 | 组 | 说明字节 | schema 字节 | Codex 计量 | 用到它的技能 |")
    print("| --- | --- | ---: | ---: | ---: | --- |")
    for name in sorted(face.tools, key=lambda tool: (list(toolsets.TOOLSETS).index(toolsets.GROUP_OF[tool]), tool)):
        description, schema = face.tools[name]
        cut = "（Codex 截断）" if codex_description_bytes(description) > CODEX_DESCRIPTION_BYTES else ""
        print(f"| `{name}` | {toolsets.GROUP_OF[name]} | {len(description.encode())}{cut} | {len(_dumps(schema))} "
              f"| {sizes[name]} | {', '.join(skills.get(name, [])) or '—'} |")
    print("\n| 组 | 默认 | 工具数 | Codex 计量 |")
    print("| --- | --- | ---: | ---: |")
    for group, tools in toolsets.TOOLSETS.items():
        listed = [tool for tool in tools if tool in face.tools]
        print(f"| {group} | {'是' if group in toolsets.DEFAULT else '否'} | {len(listed)} "
              f"| {sum(sizes[tool] for tool in listed)} |")
    total = sum(sizes[name] for name in default)
    print(f"\n默认组 {len(default)} 个工具，Codex 计量 {total} 字节，距 {CODEX_TOTAL_BYTES} 还有 {CODEX_TOTAL_BYTES - total}；"
          f"全部 {len(face.tools)} 个 {sum(sizes.values())} 字节，Codex 只放得下 {len(visible(sizes))} 个。")


if __name__ == "__main__":
    main()
