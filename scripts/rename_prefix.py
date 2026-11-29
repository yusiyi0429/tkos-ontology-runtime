#!/usr/bin/env python3
"""把仓库里的旧前缀命名换成 world（2026-11 改名用，可重跑，重跑是空操作）。

用法（在仓库根目录）：

    uv run python scripts/rename_prefix.py code        # 只开 code 一组规则
    uv run python scripts/rename_prefix.py code env    # 几组一起

每组规则按顺序做文本替换，也用同一套规则改文件路径（git mv）。README.md 不经本工具，手改。
钉定文件（迁移、契约、随包资源、支持登记）只在开了 protocol 组时处理，插件目录只在开了 plugin 组时处理，
处理时一次套上全部各组的规则，让它们在同一个 PR 里改完（钉定文件的哈希一起重钉）。

改完以后按链重算钉定值，直到不再变化：
- 某个文件的内容变了，仓库里写着它旧 sha256 的地方都换成新值；
- 带顶层 canonical_hash 的 JSON（profile），按 canon.digest_excluding 重算，旧值全仓库替换；
- DERIVED 里按内容算的值（旧版 profile 的 canonical_hash、存档请求的自摘要、两份实验批准的内容哈希），
  声明值与算出值不同就全仓库替换。注意：实验批准的哈希换成重算值，等于把 DRI 的批准记录跟着改了名。
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

Rule = tuple[str, str]

GROUPS: dict[str, list[Rule]] = {
    # 命令、包、模块与 MCP 服务器名
    "code": [
        (r"tkos_world_(mcp|cli|gate)", r"world_\1"),
        (r"tkos-memory-service", "world-ontology"),
        (r"tkos_memory_service", "world_ontology"),
        (r"tkos-memory-worker-health", "world-worker-health"),
        (r"tkos-memory-worker", "world-worker"),
        (r"tkos-memory-migrate", "world-migrate"),
        (r"tkos-memory-task-enqueue", "world-task-enqueue"),
        (r"tkos-memory-runtime-cli", "world-runtime-cli"),
        (r"tkos-governed-control", "world-control"),
        (r"tkos-world-mcp", "world-mcp"),
        (r"tkos-task-writeback", "world-task-writeback"),
        (r"tkos-gate", "world-gate"),
        (r"tkos-world-(update|claim)", r"world-\1"),
        (r"mcp__tkos-world__", "mcp__world__"),
        (r"mcp_servers\.tkos[-_]world(?![-\w])", "mcp_servers.world"),
        (r"mcp_tool_call:tkos_world/", "mcp_tool_call:world/"),
        (r"(?<![\w.@/:-])tkos-world(?=\.exe\b)", "world"),
        (r"(?<=bin/)tkos-world(?![-\w])", "world"),
        (r"(?<![\w.@/:-])tkos-world(?![-\w./])", "world"),
        (r"(?<![A-Za-z0-9])tkos_world(?![A-Za-z0-9])", "world"),
    ],
    # 环境变量、请求头、镜像名、部署路径、验收栈与 CI 里的库名、角色名
    "env": [
        (r"(?<![A-Za-z0-9])TKOS_WORLD_", "WORLD_"),
        (r"(?<![A-Za-z0-9])TKOS_", "WORLD_"),
        (r"X-TKOS-", "X-World-"),
        (r"x-tkos-", "x-world-"),
        (r"tkos/world-ontology-", "world-ontology/"),
        (r"(?<![\w.-])tkos/(?=(ontology|offline|world-02|runtime|worker)\b)", "world-ontology/"),
        (r"/opt/tkos-world-client", "/opt/world-client"),
        (r"/opt/tkos(?=/|\b)", "/opt/world-ontology"),
        (r"/var/log/tkos-runtime", "/var/log/world-runtime"),
        (r"tkos-prod-world-ontology", "world-ontology-prod"),
        (r"tkos_prod_world_ontology", "world_ontology_prod"),
        (r"tkos-test-world-ontology", "world-ontology-test"),
        (r"tkos-ontology-runtime-acceptance", "world-ontology-acceptance"),
        (r"tkos_runtime_acceptance", "world_runtime_acceptance"),
        (r"tkos_acceptance_", "world_acceptance_"),
        (r"tkos_a1_", "world_a1_"),
        (r"tkos-ci-postgres", "world-ci-postgres"),
        (r"tkos-runtime-(?!a1\b)", "world-runtime-"),
        (r"tkos_runtime_", "world_runtime_"),
        (r"tkos_world02", "world02"),
        (r"tkos-world02", "world02"),
        (r"tkos_memory_test_", "world_test_"),
    ],
    # 协议、契约与 schema id、规范化方案、URN、库内 GUC 值与契约文件名；钉定文件只在本组整体改
    "protocol": [
        (r"tkos\.world", "world"),
        (r"TKOS\.WORLD", "WORLD"),
        (r"tkos\.", "world."),
        (r"tkos-json-v1", "world-json-v1"),
        (r"urn:tkos:world(?![\w-])", "urn:world"),
        (r"urn:tkos:", "urn:world:"),
        (r"tkos-runtime-a1", "world-runtime-a1"),
        (r"(?<![\w-])tkos-(world|method|workspace|contract-a)-(?=\d+\.\d|\$|\{)", r"\1-"),
    ],
    # 插件、本机来源增量库与客户端目录；插件目录只在本组整体改
    "plugin": [
        (r"@tkos-world-local(?![-\w])", "@world-local"),
        (r"@tkos-world(?![-\w])", "@world"),
        (r"(?<=cache[/\\])tkos-world(?=[/\\])", "world"),
        (r"tkos-world(?=[/\\]world)", "world"),
        (r"tkos-ontology-runtime", "world-ontology"),
        (r"\.tkos-world", ".world"),
        (r"@tkos/world-capture", "@world-ontology/world-capture"),
        (r"tkos-world-marketplace", "world-marketplace"),
        (r"tkos-daily", "world-daily"),
        (r"tkos-capture\.json", "world-capture.json"),
    ],
    # 兜底：前几组没管到的名字（历史档、实验数据格式、示例路径、正文里的产品名）
    "rest": [
        (r"tkosworld", "worldontology"),
        (r"tkos-world-daily", "world-daily"),
        (r"tkos-world", "world"),
        (r"tkos-", "world-"),
        (r"tkos_", "world_"),
        (r"(?<![\w.])\.tkos(?![\w-])", ".world"),
        (r"@tkos(?![\w-])", "@world-ontology"),
        (r"(?<![\w.-])tkos/", "world-ontology/"),
        (r"(?<![A-Za-z0-9_])TKOS(?![A-Za-z0-9_])", "World"),
        (r"(?<![A-Za-z0-9_])tkos(?![A-Za-z0-9_])", "world"),
    ],
}

# 归某一组整体改的路径：只在开了那一组时处理，并且一次套上全部各组的规则。
# protocol：钉定文件，内容的 sha256 或 canonical_hash 被别处钉着、又写进库里。
# plugin：两个插件与本机来源增量库，随插件换版一起发。
OWNED: dict[str, tuple[str, ...]] = {
    "protocol": (
        "src/memory_service_app/migrations/",
        "docs/contracts/",
        "src/memory_service_runtime/governed/resources/",
        "docs/runtime-world-support-",
        "docs/runtime-method-registry-",
    ),
    "plugin": ("plugins/", "packages/world-capture/", "tests/world-capture/",
               "scripts/publish_world_marketplace.py", "tests/test_world_marketplace_publish.py",
               "tests/test_world_plugin_manifest.py", "tests/test_world_daily_capture_check.py",
               "tests/test_world_capture_sources_db.py", "tests/test_world_source_runs_db.py",
               "tests/test_world_daily_skill.py"),
}
SKIP = {"README.md", "scripts/rename_prefix.py"}
# 别的应用读的名字，不归本仓库改：Clark（acceptance/clark_v02 拉起的 Next 应用）读的环境变量与会话 cookie。
PROTECT = re.compile(
    r"\bTKOS_(?:MEMORY_API_KEY|MEMORY_API_BASE_URL|GRAPHKNOWLEDGE_AUTH|GRAPHKNOWLEDGE_BASE_URL|GRAPHKNOWLEDGE_MOCK"
    r"|DEV_PIN|MODE|MODEL_MOCK|SEARCH_PROVIDER|PERSIST|DATA_DIR|RUNTIME_ENABLED|RUNTIME_BASE_URL"
    r"|RUNTIME_CLARK_ORIGIN|RUNTIME_IDENTITIES_FILE|ACCESS_PASSWORD|ACCESS_SECRET)\b|\btkos_runtime_session\b")
HEX64 = re.compile(r"\b[0-9a-f]{64}\b")

# 不是文件 sha256、而是按内容算出来的钉定值：各打印一行「声明值 算出值」。在子进程里跑，每轮重新 import。
DERIVED = r'''
import copy, importlib.util, re, sys
from pathlib import Path
sys.path[:0] = ["src", "tests", "tests/protocol_a1", "."]
from memory_service_runtime.governed import canon, profile
pinned = re.search(r'LEGACY_PROFILE_CANONICAL_HASH == \(\s*"([0-9a-f]{64})"\)',
                   Path("tests/protocol_a1/test_profile_model.py").read_text()).group(1)
print(pinned, profile.LEGACY_PROFILE_CANONICAL_HASH)
spec = importlib.util.spec_from_file_location("matrix", "tests/protocol_a1/test_protocol_matrix.py")
matrix = importlib.util.module_from_spec(spec); spec.loader.exec_module(matrix)
stored = copy.deepcopy(matrix.STORED_RECORD_REQUEST); declared = stored.pop("digest")
print(declared, canon.digest(stored))
from experiments.world_v01 import gold as g1
from experiments.world_v02 import gold as g2
for g in (g1, g2):
    answers, other = g._read(g.GOLD)
    print(answers["approval"]["content_sha256"], g.content_sha256(answers, other))
'''


def derived() -> list[tuple[str, str]] | None:
    """失败返回 None：文件 sha256 还没重钉完时，导入会被随包资源的哈希校验拦下，等下一轮再算。"""
    run = subprocess.run([sys.executable, "-c", DERIVED], cwd=ROOT, capture_output=True, text=True)
    if run.returncode:
        derived.last_error = run.stderr[-2000:]
        return None
    pairs = [line.split() for line in run.stdout.splitlines() if line.strip()]
    return [(a, b) for a, b in pairs]


def tracked() -> list[str]:
    out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True).stdout
    return [p for p in out.decode().split("\0") if p and (ROOT / p).is_file()]


def read_text(path: str) -> str | None:
    data = (ROOT / path).read_bytes()
    if b"\0" in data:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def compile_rules(groups: list[str]) -> list[tuple[re.Pattern[str], str]]:
    return [(re.compile(pat), rep) for g in groups for pat, rep in GROUPS[g]]


def apply(rules, text: str) -> str:
    kept: list[str] = []

    def hide(match: re.Match[str]) -> str:
        kept.append(match.group(0))
        return f"\0{len(kept) - 1}\0"

    text = PROTECT.sub(hide, text)
    for pat, rep in rules:
        text = pat.sub(rep, text)
    return re.sub(r"\0(\d+)\0", lambda m: kept[int(m.group(1))], text)


def sha(path: str) -> str:
    return hashlib.sha256((ROOT / path).read_bytes()).hexdigest()


def canonical_hash(path: str) -> tuple[str, str] | None:
    """(声明值, 按内容算出的值)；不是带 canonical_hash 的 JSON 返回 None。"""
    if not path.endswith(".json"):
        return None
    try:
        data = json.loads((ROOT / path).read_text(encoding="utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("canonical_hash"), str):
        return None
    from memory_service_runtime.governed import canon
    return data["canonical_hash"], canon.digest_excluding(data, frozenset({"canonical_hash"}))


def replace_everywhere(texts: dict[str, str], old: str, new: str) -> None:
    for path, text in texts.items():
        if old in text:
            texts[path] = text.replace(old, new)
            (ROOT / path).write_text(texts[path], encoding="utf-8")


def main(argv: list[str]) -> int:
    groups = argv or []
    unknown = [g for g in groups if g not in GROUPS]
    if not groups or unknown:
        print(f"用法：rename_prefix.py GROUP...；可选 {', '.join(GROUPS)}", file=sys.stderr)
        return 2
    paths = tracked()
    before = {p: sha(p) for p in paths}
    stale_canon = {}
    for p in paths:
        pair = canonical_hash(p)
        if pair and pair[0] != pair[1]:
            stale_canon[p] = pair
    some = compile_rules(groups)
    every = compile_rules(list(GROUPS))

    def rules_for(path: str):
        for owner, prefixes in OWNED.items():
            if path.startswith(prefixes):
                return every if owner in groups else None
        return some

    # 1. 文本
    for p in paths:
        rules = rules_for(p)
        if p in SKIP or rules is None:
            continue
        text = read_text(p)
        if text is None:
            continue
        new = apply(rules, text)
        if new != text:
            (ROOT / p).write_text(new, encoding="utf-8")

    # 2. 路径
    moved = {}
    for p in paths:
        rules = rules_for(p)
        if p in SKIP or rules is None:
            continue
        q = apply(rules, p)
        if q != p:
            (ROOT / q).parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(["git", "mv", p, q], cwd=ROOT, check=True)
            moved[p] = q
    paths = [moved.get(p, p) for p in paths]
    before = {moved.get(p, p): h for p, h in before.items()}

    # 3. 钉定值重算到不动点
    texts = {p: t for p in paths if (t := read_text(p)) is not None}
    pinned = {h for t in texts.values() for h in HEX64.findall(t)}
    last = dict(before)
    for _ in range(50):
        changed = False
        for p in paths:
            pair = canonical_hash(p)
            if pair and pair[0] != pair[1] and p not in stale_canon:
                replace_everywhere(texts, pair[0], pair[1])
                changed = True
        pairs = derived()
        for declared, computed in pairs or []:
            if declared != computed:
                replace_everywhere(texts, declared, computed)
                changed = True
        for p in paths:
            now = sha(p)
            if now != last[p]:
                if last[p] in pinned:
                    replace_everywhere(texts, last[p], now)
                    pinned.add(now)
                    changed = True
                last[p] = now
        if not changed:
            if pairs is None:
                print("DERIVED 里的值算不出来（子进程失败），钉定值没有收敛：\n" + derived.last_error, file=sys.stderr)
                return 1
            break
    else:
        print("钉定值 50 轮仍未收敛", file=sys.stderr)
        return 1
    for p, (declared, computed) in stale_canon.items():
        print(f"注意：{p} 改名前 canonical_hash 就对不上（声明 {declared}，算出 {computed}），没有动它")
    print(f"改了 {sum(1 for p in paths if sha(p) != before[p])} 个文件，移动 {len(moved)} 个路径")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
