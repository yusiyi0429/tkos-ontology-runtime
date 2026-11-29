"""改名（ADR-0031）之后仓库里不再有旧前缀；首页 README 不提前公司的产品和系统名。"""
from __future__ import annotations

from pathlib import Path
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
OLD_PREFIX = "t" + "kos"  # 拆开写，本文件自己才不会被搜到


def _git_grep(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "grep", *args], cwd=ROOT, capture_output=True, text=True)


def test_no_tracked_file_carries_the_old_prefix():
    if not (ROOT / ".git").exists():
        pytest.skip("不在 git 检出里")
    found = _git_grep("-l", "-i", "-a", OLD_PREFIX)
    assert found.returncode == 1, f"这些文件还有旧前缀：\n{found.stdout}{found.stderr}"


def test_readme_names_no_former_company_product():
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    for name in ("Clark", "clark", "天枢", "tianshu"):
        assert name not in text, name
