"""automerge 合并前的两道门（scripts/automerge_gate.py）：核验记录对得上当前 head；改了迁移的分支已跟上 main。

夹具在 tests/fixtures/automerge_gate/，都是 `--dump` 照合并前一刻的 main（合并提交的第一个父提交）现查的真实数据：
pr306 是 0053 在 0055 之后合入，pr455 是带迁移、落后 main 2 个提交合入；pr393 另补了一条构造的核验记录（见文件里的
_constructed），它在核验之后又推了一个改代码的提交。不连数据库，`gh` 用假的。
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "automerge_gate"
_spec = importlib.util.spec_from_file_location("automerge_gate", ROOT / "scripts" / "automerge_gate.py")
gate = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = gate  # dataclass 要在 sys.modules 里找到模块
_spec.loader.exec_module(gate)

HEAD, OLD = "1" * 40, "2" * 40
WRITER, READER = "writer-1", "reader-1"
MIGRATION = "src/memory_service_app/migrations/0071_next.sql"


def comment(login: str, body: str, kind: str = "User") -> dict:
    return {"user": {"login": login, "type": kind}, "body": body}


def record(sha: str, login: str = WRITER, kind: str = "User") -> dict:
    return comment(login, f"独立核验通过：{sha}\n<!-- verified-head: {sha} -->", kind)


def snapshot(*comments: dict, files=("README.md",), behind_by=0, permissions=None) -> dict:
    return {"pr": 7, "head": HEAD, "comments": list(comments),
            "permissions": {WRITER: "write", READER: "read"} if permissions is None else permissions,
            "files": list(files),
            "behind_by": behind_by, "main": "f" * 40, "main_migrations": ["0069_a.sql", "0070_b.sql"]}


def codes(snap: dict) -> list[str]:
    return [problem.code for problem in gate.decide(snap)]


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("permission", ["admin", "write"])
def test_a_record_for_the_head_from_someone_who_can_write_lets_it_through(permission):
    assert codes(snapshot(record(HEAD), permissions={WRITER: permission})) == []


def test_a_record_for_an_earlier_head_blocks_until_the_new_head_is_recorded():
    assert codes(snapshot(record(OLD))) == ["stale-record"]
    assert codes(snapshot(record(OLD), record(HEAD))) == []


def test_a_short_or_uppercase_sha_is_not_a_record():
    assert codes(snapshot(comment(WRITER, f"<!-- verified-head: {HEAD[:7]} -->"))) == ["no-record"]
    lettered = {**snapshot(comment(WRITER, f"<!-- verified-head: {'AB' * 20} -->")), "head": "ab" * 20}
    assert codes(lettered) == ["no-record"]


def test_without_any_record_it_is_blocked():
    assert codes(snapshot(comment(WRITER, f"看过了 {HEAD}"))) == ["no-record"]


@pytest.mark.parametrize("by", [
    record(HEAD, READER),                                  # 只有读权限
    record(HEAD, "stranger"),                              # 查不到权限
    record(HEAD, "github-actions[bot]", kind="Bot"),       # bot 即使权限表里写着 write 也不认
], ids=["read", "unknown", "bot"])
def test_records_from_accounts_that_cannot_write_do_not_count(by):
    permissions = {WRITER: "write", READER: "read", "github-actions[bot]": "write"}
    assert codes(snapshot(by, permissions=permissions)) == ["no-record"]


def test_a_pr_with_a_migration_must_contain_current_main():
    assert codes(snapshot(record(HEAD), files=[MIGRATION], behind_by=1)) == ["behind-main"]
    assert codes(snapshot(record(HEAD), files=[MIGRATION], behind_by=0)) == []


@pytest.mark.parametrize("files", [["src/world.py"], ["src/memory_service_app/migrations/__init__.py"]])
def test_a_pr_without_a_migration_may_lag_behind_main(files):
    assert codes(snapshot(record(HEAD), files=files, behind_by=5)) == []


def test_a_new_migration_numbered_below_mains_latest_is_blocked_even_when_up_to_date():
    late = "src/memory_service_app/migrations/0070_a_late.sql"
    assert codes(snapshot(record(HEAD), files=[late], behind_by=0)) == ["migration-order"]


def test_replay_393_verified_then_changed_code_is_blocked():
    snap = fixture("pr393")
    assert codes(snap) == ["stale-record"]
    # 带迁移（0065）、合并前跟上了 main：按真正合并的那个 head 重发记录就能合
    snap["comments"].append(record(snap["head"], "yusiyi0429"))
    assert codes(snap) == []


def test_replay_306_up_to_date_but_numbered_below_main_is_blocked():
    snap = fixture("pr306")
    assert snap["behind_by"] == 0                          # 只看落后与否拦不住 #306
    assert codes(snap) == ["no-record", "migration-order"]
    snap["comments"].append(record(snap["head"]))
    snap["permissions"][WRITER] = "write"
    assert codes(snap) == ["migration-order"]


def test_replay_455_with_a_migration_and_behind_main_is_blocked():
    snap = fixture("pr455")
    snap["comments"].append(record(snap["head"]))
    snap["permissions"][WRITER] = "write"
    assert codes(snap) == ["behind-main"]


class FakeGh:
    """按路径给录好的 `gh api` 输出，记下每次调用。"""

    def __init__(self, responses: dict):
        self.responses, self.calls = responses, []

    def __call__(self, argv, **kwargs):
        assert argv[:2] == ["gh", "api"]
        self.calls.append(argv[2:])
        path = next(arg for arg in argv[2:] if not arg.startswith("-"))
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(self.responses.get(path, {})))

    def posted(self) -> list[str]:
        return [args[2].removeprefix("body=") for args in self.calls if args[1:2] == ["-f"]]


def api(comments: list[dict]) -> dict:
    repo = "repos/o/r"
    return {
        f"{repo}/issues/7/comments": [[{**c, "user": {**c["user"], "id": 1}, "id": 9} for c in comments]],
        f"{repo}/collaborators/{WRITER}/permission": {"permission": "write", "role_name": "maintain"},
        f"{repo}/pulls/7/files": [[{"filename": MIGRATION, "status": "added", "patch": "..."}]],
        f"{repo}/compare/main...{HEAD}": {"behind_by": 0, "base_commit": {"sha": "f" * 40}},
        f"{repo}/contents/src/memory_service_app/migrations?ref={'f' * 40}":
            [{"name": "0070_b.sql"}, {"name": "__init__.py"}],
    }


def test_posts_one_notice_per_head_and_reason_and_asks_only_recorders_for_permissions(monkeypatch):
    argv = ["--pr", "7", "--head", HEAD, "--repo", "o/r", "--post"]
    comments = [record(OLD), comment("someone", "LGTM"), record(HEAD, "github-actions[bot]", kind="Bot")]
    first = FakeGh(api(comments))
    monkeypatch.setattr(gate.subprocess, "run", first)
    assert gate.main(argv) == gate.BLOCKED
    [body] = first.posted()
    assert OLD in body and HEAD in body
    assert [args[0] for args in first.calls if "/collaborators/" in args[0]] == [f"repos/o/r/collaborators/{WRITER}/permission"]

    again = FakeGh(api([*comments, comment("github-actions[bot]", body, kind="Bot")]))
    monkeypatch.setattr(gate.subprocess, "run", again)
    assert gate.main(argv) == gate.BLOCKED
    assert again.posted() == []

    verified = FakeGh(api([*comments, record(HEAD)]))
    monkeypatch.setattr(gate.subprocess, "run", verified)
    assert gate.main(argv) == 0
    assert verified.posted() == []


def test_snapshot_replay_exit_codes(tmp_path):
    assert gate.main(["--snapshot", str(FIXTURES / "pr393.json")]) == gate.BLOCKED
    passing = tmp_path / "passing.json"
    passing.write_text(json.dumps(snapshot(record(HEAD))), encoding="utf-8")
    assert gate.main(["--snapshot", str(passing)]) == 0
