"""automerge 合并后自己关 PR 关联的 issue：用 GITHUB_TOKEN 合并时 GitHub 不按 PR 里的关闭关键字关票
（2026-12-04 实测：#29、#32、#37 正文都写了 Closes，接口的 closingIssuesReferences 也列着，合并后 #25、#30、#34 都没关）。
把那一步的 shell 摘出来，用假的 gh 跑：只关本仓库、还开着的；查不到关联时只警告，不让工作流红。不需要数据库，也不连 GitHub。"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "automerge.yml"
STEP = "关闭 PR 关联的 issue"
REPO = "yusiyi0429/world-ontology"

FAKE_GH = """#!/bin/bash
printf '%s\\n' "$*" >> "$STUB_LOG"
case "$1 $2" in
  "pr view")    [ -z "${STUB_PR_FAIL:-}" ] || exit 1; cat "$STUB_DIR/pr.json" ;;
  "issue view") cat "$STUB_DIR/issue-$3.json" ;;
  "issue close") [ "$3" != "${STUB_CLOSE_FAIL:-}" ] || exit 1 ;;
  *) echo "假 gh 不认得：$*" >&2; exit 9 ;;
esac
"""


def workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def steps() -> list[dict]:
    return workflow()["jobs"]["merge"]["steps"]


def step() -> dict:
    found = [s for s in steps() if s.get("name") == STEP]
    assert len(found) == 1, f"automerge.yml 里要有且只有一步叫「{STEP}」"
    return found[0]


def ref(number: int, repo: str = REPO) -> dict:
    owner, name = repo.split("/")
    return {"number": number, "repository": {"name": name, "owner": {"login": owner}}}


def run_step(tmp_path: Path, refs: list[dict], states: dict[int, str], pr_json: str | None = None,
             **env: str) -> tuple[subprocess.CompletedProcess, list[str]]:
    if shutil.which("jq") is None:
        pytest.skip("本机没有 jq")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(FAKE_GH, encoding="utf-8")
    gh.chmod(0o755)
    (tmp_path / "pr.json").write_text(pr_json or json.dumps({"closingIssuesReferences": refs}), encoding="utf-8")
    for number, state in states.items():
        (tmp_path / f"issue-{number}.json").write_text(json.dumps({"state": state}), encoding="utf-8")
    log = tmp_path / "gh.log"
    log.touch()
    result = subprocess.run(
        # 没写 shell: 时 Actions 跑的是 bash -e，这一步自己再 set -uo pipefail；这里一并带上：哪条命令失败没接住，这里就会红
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", step()["run"]],
        env={**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "STUB_DIR": str(tmp_path),
             "STUB_LOG": str(log), "GH_REPO": REPO, "PR": "37", **env},
        capture_output=True, text=True, check=False,
    )
    return result, log.read_text(encoding="utf-8").splitlines()


def closed(calls: list[str]) -> list[str]:
    return [call.split()[2] for call in calls if call.startswith("issue close ")]


def test_the_step_runs_only_after_a_merge_and_the_token_may_write_issues():
    names = [s.get("name") for s in steps()]
    assert names.index(STEP) > names.index("判定并合并")
    assert step()["if"] == "${{ !cancelled() && steps.merge.outputs.merged == 'true' }}"
    assert step()["env"]["PR"] == "${{ steps.merge.outputs.pr }}"
    assert workflow()["permissions"]["issues"] == "write"


def test_closes_only_open_issues_of_this_repository(tmp_path):
    refs = [ref(34), ref(30), ref(5, "someone/else"), ref(36, REPO.upper())]
    result, calls = run_step(tmp_path, refs, {34: "OPEN", 30: "CLOSED", 36: "OPEN"})
    assert result.returncode == 0, result.stderr
    assert closed(calls) == ["34", "36"]
    assert not any(call.startswith("issue view 5") for call in calls)
    close = next(call for call in calls if call.startswith("issue close 34"))
    assert "--reason completed" in close and "#37" in close


def test_nothing_linked_closes_nothing(tmp_path):
    result, calls = run_step(tmp_path, [], {})
    assert result.returncode == 0, result.stderr
    assert closed(calls) == []


def test_lookup_or_close_failures_only_warn(tmp_path):
    result, calls = run_step(tmp_path, [ref(34)], {34: "OPEN"}, STUB_PR_FAIL="1")
    assert result.returncode == 0, result.stderr
    assert closed(calls) == [] and "::warning::" in result.stdout

    second = tmp_path / "close-fails"
    second.mkdir()
    result, calls = run_step(second, [ref(34), ref(35)], {34: "OPEN", 35: "OPEN"}, STUB_CLOSE_FAIL="34")
    assert result.returncode == 0, result.stderr
    assert closed(calls) == ["34", "35"] and "::warning::" in result.stdout

    third = tmp_path / "view-fails"
    third.mkdir()
    result, calls = run_step(third, [ref(34), ref(35)], {35: "OPEN"})   # 没有 issue-34.json：查 #34 的状态失败
    assert result.returncode == 0, result.stderr
    assert closed(calls) == ["35"] and "::warning::" in result.stdout


def test_unreadable_lookup_only_warns(tmp_path):
    result, calls = run_step(tmp_path, [], {}, pr_json="不是 JSON")
    assert result.returncode == 0, result.stderr
    assert closed(calls) == [] and "::warning::" in result.stdout
