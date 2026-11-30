"""入库的完整契约 contracts/world-service-openapi.json 与应用导出的逐字节一致（#20）。

用独立进程跑导出脚本的 --check：导出配置由脚本在导入应用前设好，不受本测试进程里已导入的应用和环境影响。
失败时脚本的输出里有重新导出的命令。
"""
from __future__ import annotations

from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def test_the_checked_in_contract_is_the_app_export():
    done = subprocess.run([sys.executable, str(ROOT / "scripts" / "export_openapi.py"), "--check"],
                          cwd=ROOT, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stdout + done.stderr
