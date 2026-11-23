"""采集队列的 TLA+ 模型按改动路径进 CI：模型覆盖哪些代码只在 verification/capture_queue/covered-paths.txt 记一份，
workflow 的触发路径和技能说明第 1 步的命令都要和它一致；TLC 的下载地址与校验和只在撤权栅栏的 check.py 记一份，
两个模型共用。模型里每道防线在代码里的那几行记在 anchors.tsv，这里逐行核还在：代码里删了或改了防线，
这里先红，提醒按技能第 3 步跑对应的变体。不需要数据库，也不跑 TLC。"""
from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
MODEL = ROOT / "verification" / "capture_queue"
COVERED = MODEL / "covered-paths.txt"
ANCHORS = MODEL / "anchors.tsv"
SKILL = ROOT / ".claude" / "skills" / "verify-capture-queue" / "SKILL.md"
WORKFLOW = ROOT / ".github" / "workflows" / "capture-queue.yml"
# 除了被覆盖的代码，模型本身、共用的 TLC 运行器、技能说明（记着同步提交）和这份 workflow 改了也要跑
ALWAYS = ["verification/capture_queue/**", "verification/authority_fence/check.py",
          ".claude/skills/verify-capture-queue/SKILL.md", ".github/workflows/capture-queue.yml"]


def covered() -> list[str]:
    return [line.strip() for line in COVERED.read_text(encoding="utf-8").splitlines() if line.strip()]


def anchors() -> list[tuple[str, str, str]]:
    rows = [line.split("\t") for line in ANCHORS.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.startswith("#")]
    assert all(len(row) == 3 for row in rows), "anchors.tsv 每行三栏：防线、文件、代码行"
    return [(guard, path, code) for guard, path, code in rows]


def guards() -> list[str]:
    """CaptureQueue.tla 里 `\\* 下面每个开关是代码里的一道防线` 之后列的常量。"""
    text = (MODEL / "CaptureQueue.tla").read_text(encoding="utf-8")
    block = text.split("下面每个开关是代码里的一道防线", 1)[1].split("ASSUME", 1)[0]
    return re.findall(r"^\s{4}(\w+),?\s+\\\*", block, re.MULTILINE)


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
    commands = [line for line in text.splitlines() if line.startswith("git diff --stat ")]
    assert commands == [f"git diff --stat {recorded[0]} -- " + " ".join(covered())]


def test_the_workflow_takes_tlc_from_the_shared_runner():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert 'sys.path.insert(0, "verification/authority_fence"); import check' in text
    assert "check.TLC_URL" in text and "check.TLC_SHA256" in text
    assert "github.com/tlaplus" not in text and not re.search(r"\b[0-9a-f]{64}\b", text)
    assert "python3 verification/capture_queue/check.py" in text
    assert "tlaplus" not in (MODEL / "check.py").read_text(encoding="utf-8")


def test_every_guard_has_code_anchors_and_a_mutation():
    names = guards()
    assert names == ["JudgeFailureCap", "AloneBatch", "LoginNoDoubling", "CallFailureCounts", "JudgeProbe", "ProbeAnyClass"]
    assert sorted({guard for guard, _, _ in anchors()}) == sorted(names)
    for guard in names:
        flipped = [cfg.name for cfg in (MODEL / "mutations").glob("*.cfg")
                   if re.search(rf"^\s*{guard}\s*=\s*FALSE\s*$", cfg.read_text(encoding="utf-8"), re.MULTILINE)]
        assert flipped, f"没有关掉 {guard} 的变体"


def test_every_anchor_is_still_in_the_code():
    missing = []
    for guard, path, code in anchors():
        assert path in covered(), f"{path} 不在 covered-paths.txt 里"
        lines = [line.strip() for line in (ROOT / path).read_text(encoding="utf-8").splitlines()]
        if code not in lines:
            missing.append(f"{guard}：{path} 里找不到 `{code}`")
    assert missing == [], ("模型里的防线在代码里那一行没了或改了。按 .claude/skills/verify-capture-queue 第 3 步："
                           "跑关掉这道防线的变体看会坏哪条规则；改动是有意的，核完模型再改 anchors.tsv。\n" + "\n".join(missing))
