"""撤权栅栏的 TLA+ 模型按改动路径进 CI：模型覆盖哪些代码只在 verification/authority_fence/covered-paths.txt 记一份，
workflow 的触发路径和技能说明第 1 步的命令都要和它一致；TLC 的下载地址与校验和只在 check.py 记一份，workflow 从它取。
不需要数据库，也不跑 TLC。"""
from __future__ import annotations

import importlib.util
from pathlib import Path
import re

import yaml

ROOT = Path(__file__).resolve().parents[1]
MODEL = ROOT / "verification" / "authority_fence"
COVERED = MODEL / "covered-paths.txt"
SKILL = ROOT / ".claude" / "skills" / "verify-authority-fence" / "SKILL.md"
WORKFLOW = ROOT / ".github" / "workflows" / "authority-fence.yml"
# 除了被覆盖的代码，模型本身、技能说明（记着同步提交）和这份 workflow 改了也要跑
ALWAYS = ["verification/authority_fence/**", ".claude/skills/verify-authority-fence/SKILL.md",
          ".github/workflows/authority-fence.yml"]

_spec = importlib.util.spec_from_file_location("authority_fence_check", MODEL / "check.py")
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)


def covered() -> list[str]:
    return [line.strip() for line in COVERED.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_every_covered_path_exists():
    assert covered(), "covered-paths.txt 是空的"
    assert len(covered()) == len(set(covered()))
    assert [path for path in covered() if not (ROOT / path).exists()] == []


def test_the_workflow_triggers_on_exactly_the_covered_paths():
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    triggers = workflow.get("on") or workflow[True]        # YAML 1.1 把 on 读成 True
    wanted = [f"{path}/**" if (ROOT / path).is_dir() else path for path in covered()] + ALWAYS
    assert triggers["pull_request"]["paths"] == wanted
    assert triggers["push"] == {"branches": ["main"], "paths": wanted}


def test_the_skill_command_lists_the_same_paths_and_names_one_sync_commit():
    text = SKILL.read_text(encoding="utf-8")
    recorded = re.findall(r"同步提交：`([0-9a-f]{40})`", text)
    assert len(recorded) == 1
    # 第 1 步的命令把路径写全（能原样粘贴运行），和记下的同步提交比；路径要和 covered-paths.txt 逐项相同
    commands = [line for line in text.splitlines() if line.startswith("git diff --stat ")]
    assert commands == [f"git diff --stat {recorded[0]} -- " + " ".join(covered())]


def test_the_workflow_takes_tlc_from_check_py():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert check.TLC_TOOL == (
        "http:tla2tools[url=https://github.com/tlaplus/tlaplus/releases/download/v1.7.4/tla2tools.jar,"
        "checksum=sha256:936a262061c914694dfd669a543be24573c45d5aa0ff20a8b96b23d01e050e88]@1.7.4")
    assert check.TLC_TOOL == f"http:tla2tools[url={check.TLC_URL},checksum=sha256:{check.TLC_SHA256}]@{check.TLC_VERSION}"
    assert "check.TLC_URL" in text and "check.TLC_SHA256" in text
    assert check.TLC_URL not in text and check.TLC_SHA256 not in text
    assert "python3 verification/authority_fence/check.py" in text
