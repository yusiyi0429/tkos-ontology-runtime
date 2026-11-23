"""automerge 合并前的两道门：核验记录对得上当前 head；改了迁移的分支已跟上 main。

    # workflow 里：门没过就在 PR 上留言（同一个 head、同样的原因只留一次）
    uv run --frozen --no-dev python scripts/automerge_gate.py --pr 123 --head <sha> --post
    # 回放：按合并前一刻的 main（合并提交的第一个父提交）现查接口，或读录好的快照；都不留言
    uv run python scripts/automerge_gate.py --pr 306 --head <sha> --base <main 当时的提交> [--dump 快照.json]
    uv run python scripts/automerge_gate.py --snapshot tests/fixtures/automerge_gate/pr306.json

1. 核验记录：独立核验通过后，有写权限的人在 PR 上发评论，带 `<!-- verified-head: <40 位 sha> -->`。
   只认 `collaborators/<login>/permission` 是 admin 或 write 的真人账号，不认 bot（#393、#468 都是核验之后又推了提交）。
   当前 head 不在这些记录里就不合。
2. 迁移：PR 改了 `src/memory_service_app/migrations/*.sql` 时，head 要已包含当前 main（compare 的 behind_by 为 0），
   新迁移也不能排在 main 最大的文件名之前（#306 的 0053 在 0054、0055 之后合入）。两个 PR 各自对着旧 main 过了检查，
   先合大号再合小号，CI 看不出来，合并时对着现在的 main 才看得出。不改迁移的 PR 不要求跟上 main。

退出码：0 两道门都过；3 没过（已列出原因）；其他是脚本或接口出错。
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
from typing import Literal, TypedDict

from memory_service_app.migrate import out_of_order

ROOT = Path(__file__).resolve().parents[1]
# 仓库里的路径，不从装好的包反推：非 editable 安装时包在 .venv 下，比出来的路径就悄悄对不上了
MIGRATIONS = PurePosixPath("src/memory_service_app/migrations")
assert (ROOT / MIGRATIONS).is_dir(), MIGRATIONS
# 写法和 automerge.yml 里触发重判的 contains 一致，空格不能省
VERIFIED_HEAD = re.compile(r"<!-- verified-head: ([0-9a-f]{40}) -->")
# permission 字段把 maintain 归进 write、triage 归进 read
WRITERS = frozenset({"admin", "write"})
LOGIN = re.compile(r"[A-Za-z0-9-]+\Z")
BLOCKED = 3


class Snapshot(TypedDict):
    """判定要的全部输入，字段名照 GitHub 接口，只留用得上的。"""
    pr: int
    head: str                        # 要合并的提交
    comments: list[dict]             # issues/<n>/comments：{"user": {"login", "type"}, "body"}
    permissions: dict[str, str]      # 发过核验记录的真人账号 -> collaborators/<login>/permission 的 permission
    files: list[str]                 # pulls/<n>/files 的 filename
    behind_by: int                   # compare/<main>...<head>
    main: str                        # 比对时 main 的提交
    main_migrations: list[str]       # 这个提交上迁移目录里的 .sql


Code = Literal["no-record", "stale-record", "behind-main", "migration-order"]


@dataclass(frozen=True)
class Problem:
    code: Code
    text: str


def _records(snapshot: Snapshot) -> list[str]:
    """有写权限的真人在评论里记下的核验 head，按评论先后。"""
    return [sha for comment in snapshot["comments"]
            if comment["user"]["type"] == "User"
            and snapshot["permissions"].get(comment["user"]["login"]) in WRITERS
            for sha in VERIFIED_HEAD.findall(comment["body"] or "")]


def _verification(snapshot: Snapshot) -> list[Problem]:
    head, records = snapshot["head"], _records(snapshot)
    if head in records:
        return []
    ask = "核过的那个提交的 40 位 sha"
    if records:
        return [Problem("stale-record", f"head 已变：最近一条核验记录是 `{records[-1]}`，当前 head 是 `{head}`。"
                                        f"重核新的这一版（只核新改的部分），通过后再发一条带 `<!-- verified-head: <{ask}> -->` 的评论。")]
    return [Problem("no-record", f"没有当前 head `{head}` 的核验记录。独立核验通过后，由有写权限的人发一条带 "
                                 f"`<!-- verified-head: <{ask}> -->` 的评论；bot 和没有写权限的账号发的不认。")]


def _migrations(snapshot: Snapshot) -> list[Problem]:
    changed = {path.name for path in map(PurePosixPath, snapshot["files"])
               if path.parent == MIGRATIONS and path.suffix == ".sql"}
    if not changed:
        return []
    found = []
    if snapshot["behind_by"]:
        found.append(Problem("behind-main", f"这个 PR 改了迁移，分支落后 main {snapshot['behind_by']} 个提交：先 `gh pr update-branch {snapshot['pr']}` "
                                            "把 main 合进来，让检查对着现在的 main 重跑；head 变了，要按新 head 重发核验记录。"))
    on_main = snapshot["main_migrations"]
    late = out_of_order(on_main, changed - set(on_main))
    if late:
        found.append(Problem("migration-order", f"{', '.join(late)} 排在 main 上最大的 {max(on_main)} 之前："
                                                "改用下一个未用的编号重命名。"))
    return found


def decide(snapshot: Snapshot) -> list[Problem]:
    return _verification(snapshot) + _migrations(snapshot)


def notice(snapshot: Snapshot, problems: list[Problem]) -> str | None:
    """要留在 PR 上的说明；同一个 head、同样的原因已经留过就不再留。"""
    marker = f"<!-- automerge-gate: {snapshot['head']} {' '.join(p.code for p in problems)} -->"
    if any(marker in (comment["body"] or "") for comment in snapshot["comments"]):
        return None
    return "\n".join([f"automerge 没有合并 `{snapshot['head']}`：", *(f"- {p.text}" for p in problems), "", marker])


def _gh(*args: str) -> object:
    return json.loads(subprocess.run(["gh", "api", *args], check=True, capture_output=True, text=True).stdout)


def _pages(path: str) -> list[dict]:
    return [item for page in _gh("--paginate", "--slurp", path) for item in page]


def fetch(repo: str, pr: int, head: str, base: str) -> Snapshot:
    comments = [{"user": {"login": c["user"]["login"], "type": c["user"]["type"]}, "body": c["body"]}
                for c in _pages(f"repos/{repo}/issues/{pr}/comments")]
    recorders = sorted({c["user"]["login"] for c in comments
                        if c["user"]["type"] == "User" and LOGIN.match(c["user"]["login"])
                        and VERIFIED_HEAD.search(c["body"] or "")})
    compare = _gh(f"repos/{repo}/compare/{base}...{head}")
    main = compare["base_commit"]["sha"]
    return {
        "pr": pr,
        "head": head,
        "comments": comments,
        "permissions": {login: _gh(f"repos/{repo}/collaborators/{login}/permission")["permission"] for login in recorders},
        "files": [f["filename"] for f in _pages(f"repos/{repo}/pulls/{pr}/files")],
        "behind_by": compare["behind_by"],
        "main": main,
        "main_migrations": sorted(entry["name"] for entry in _gh(f"repos/{repo}/contents/{MIGRATIONS}?ref={main}")
                                  if entry["name"].endswith(".sql")),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--snapshot", type=Path, help="读录好的快照，不调接口")
    source.add_argument("--pr", type=int)
    parser.add_argument("--head", help="要合并的提交（--pr 时必填）")
    parser.add_argument("--base", default="main", help="对照的 main；回放时给合并提交的第一个父提交")
    parser.add_argument("--repo", default=os.environ.get("GH_REPO"))
    parser.add_argument("--dump", type=Path, help="把现查到的快照写到这个文件")
    parser.add_argument("--post", action="store_true", help="门没过时在 PR 上留言")
    args = parser.parse_args(argv)
    if args.snapshot:
        if args.post or args.dump:
            parser.error("--snapshot 不调接口，不能和 --post、--dump 一起用")
        snapshot = json.loads(args.snapshot.read_text(encoding="utf-8"))
    else:
        if not args.head or not args.repo:
            parser.error("--pr 要同时给 --head 与 --repo（或设 GH_REPO）")
        snapshot = fetch(args.repo, args.pr, args.head, args.base)
        if args.dump:
            source = " ".join(["scripts/automerge_gate.py", *(sys.argv[1:] if argv is None else argv)])
            args.dump.write_text(json.dumps({"_source": source, **snapshot}, ensure_ascii=False, indent=1) + "\n",
                                 encoding="utf-8")
    problems = decide(snapshot)
    if not problems:
        print(f"#{snapshot['pr']} 的 {snapshot['head']} 两道门都过了。")
        return 0
    for problem in problems:
        print(f"{problem.code}: {problem.text}")
    body = notice(snapshot, problems)
    if args.post and body:
        _gh(f"repos/{args.repo}/issues/{snapshot['pr']}/comments", "-f", f"body={body}")
        print(f"已在 #{snapshot['pr']} 上留言。")
    return BLOCKED


if __name__ == "__main__":
    sys.exit(main())
