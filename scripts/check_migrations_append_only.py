"""迁移目录相对基线只许追加，且新文件排在基线最大的文件名之后。

    uv run python scripts/check_migrations_append_only.py --base origin/main [--head HEAD]

不给 --head 时比的是工作区。CI 在 PR 上跑：基线已有的迁移改、删、改名，或新文件编号排在基线最大号之前
（#306 的 0053 在 0054、0055 之后合入），都失败，并说该怎么改。
"""
from __future__ import annotations

import argparse
from pathlib import Path
import subprocess
import sys

from memory_service_app.migrate import MIGRATIONS_DIR, out_of_order

ROOT = Path(__file__).resolve().parents[1]
DIRECTORY = MIGRATIONS_DIR.relative_to(ROOT).as_posix()
# ADR-0031：去掉旧前缀的那次改名原地改写了已有迁移。只对它的 PR 基线（改名第二批合并后的 main）放行「改」，
# 删、改名和编号排前照样拦；main 前进以后这个基线不再出现，规则自动恢复。
IN_PLACE_REWRITE_BASES = frozenset({"5a8438037b0bee1b350404d2a4f8f451bddcc9ab"})


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True, text=True).stdout


def _names(ref: str | None) -> set[str]:
    if ref is None:
        return {path.name for path in MIGRATIONS_DIR.glob("*.sql")}
    return {Path(line).name for line in _git("ls-tree", "--name-only", ref, f"{DIRECTORY}/").splitlines() if line.endswith(".sql")}


def problems(base: str, head: str | None) -> list[str]:
    compared = [base] if head is None else [base, head]
    touched = [line.split("\t") for line in _git("diff", "--name-status", "--no-renames", *compared, "--", DIRECTORY).splitlines()]
    rewrite = _git("rev-parse", "--verify", f"{base}^{{commit}}").strip() in IN_PLACE_REWRITE_BASES
    found = [f"{Path(path).name} 在基线上已有，不能{'删' if status == 'D' else '改'}：要改结构就新加一个迁移"
             for status, path in touched if status != "A" and not (rewrite and status == "M")]
    base_names = _names(base)
    late = out_of_order(base_names, _names(head) - base_names)
    found += [f"{name} 排在基线最大的 {max(base_names)} 之前：改用下一个未用的编号重命名" for name in late]
    return found


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", required=True)
    parser.add_argument("--head")
    args = parser.parse_args()
    found = problems(args.base, args.head)
    for line in found:
        print(line, file=sys.stderr)
    sys.exit(1 if found else 0)


if __name__ == "__main__":
    main()
