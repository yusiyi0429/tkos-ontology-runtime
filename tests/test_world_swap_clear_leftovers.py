"""h6 停下以后的清理（h6-clear-leftovers.sh，本人 11/19 定）：先核 .env、部署文件已拷回，三个应用容器跑换前那一版，
库没多出迁移；都对才把上一趟留下的 $SRC、$BAK、$SNAP 改名为 .stopped-<时间>（不删）。h6 遇到留下的东西照旧停。
用 test_world_swap_image_refs 的假 docker 真跑一趟 h6，让它停在预检（第 3 步之后，三样都留下了）。不需要数据库。"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess

import pytest

from tests.test_world_swap_image_refs import (FAKE_CURL, KIT, NEW_DEPLOY, OLD_DEPLOY, OLD_ENV, PREV_RUNTIME, openapi,
                                              stop_at_preflight, swap_host)

STOPPED = re.compile(r"\.stopped-\d{14}$")
FAKE_DATE = f"""#!/bin/sh
if [ "$*" = "+%Y%m%d%H%M%S" ]; then echo "$FAKE_NOW"; else exec {shutil.which('date')} "$@"; fi
"""
NOW, ONE_SECOND_LATER = "20261120090000", "20261120090001"


def stopped_swap(tmp_path: Path) -> tuple[Path, Path, dict, str]:
    """h6 停在预检：已解源码、改了 .env、换了部署文件（留底在 deployed/）。返回套件、固定目录、环境和回退命令。"""
    host, app, env = swap_host(tmp_path, OLD_DEPLOY)
    for name in ("h6-clear-leftovers.sh", "h1-readonly.sh"):
        shutil.copy2(KIT / name, host / name)
    _, command = stop_at_preflight(host, env)
    return host, app, env, command


def leftovers(app: Path) -> dict[str, Path]:
    release = app / "releases"
    bak = next(app.glob(".env.bak-*-20261111.2"), app / ".env.bak-missing")
    return {"src": release / "20261112.1" / "src", "bak": bak, "snap": release / "world-02-20261111.2" / "deployed"}


def stopped_names(app: Path) -> list[Path]:
    return sorted(p for p in app.rglob("*") if STOPPED.search(p.name))


def clear(host: Path, env: dict, now: str = NOW) -> subprocess.CompletedProcess:
    date = host.parent / "bin" / "date"
    date.write_text(FAKE_DATE, encoding="utf-8")
    date.chmod(0o755)
    return subprocess.run(["bash", str(host / "h6-clear-leftovers.sh")], capture_output=True, text=True, check=False,
                          env={**env, "FAKE_NOW": now})


def set_state(tmp_path: Path, **changes) -> None:
    path = tmp_path / "state.json"
    state = json.loads(path.read_text(encoding="utf-8"))
    for key, value in changes.items():
        if key == "containers":
            state["containers"].update(value)
        else:
            state[key] = value
    path.write_text(json.dumps(state), encoding="utf-8")


def assert_nothing_moved(app: Path, done: subprocess.CompletedProcess, reason: str) -> None:
    assert done.returncode == 2, done.stdout + done.stderr
    last = done.stdout.splitlines()[-1]
    assert last.startswith("停下：") and reason in last and last.endswith("什么都没挪"), done.stdout
    assert "LEFTOVERS_CLEARED" not in done.stdout
    assert all(p.exists() for p in leftovers(app).values()) and stopped_names(app) == []


def test_h6_leaves_three_things_and_says_to_run_the_clear_script(tmp_path):
    host, app, env, command = stopped_swap(tmp_path)
    assert all(p.exists() for p in leftovers(app).values())
    assert subprocess.run(["bash", "-c", command], check=False).returncode == 0
    # 拷回后原样重跑 h6：照旧停在第 0 步，提示先跑清理脚本，不自动挪
    done = subprocess.run(["bash", str(host / "h6-swap.sh")], capture_output=True, text=True, check=False, env=env)
    assert done.returncode == 2 and "停下：目标已存在" in done.stdout and "先跑 h6-clear-leftovers.sh" in done.stdout, done.stdout
    assert all(p.exists() for p in leftovers(app).values()) and stopped_names(app) == []
    # 只剩留底目录：h6 走到第 3 步停，同样指向清理脚本
    for name in ("src", "bak"):
        path = leftovers(app)[name]
        path.rename(path.with_name(path.name + ".by-hand"))
    done = subprocess.run(["bash", str(host / "h6-swap.sh")], capture_output=True, text=True, check=False, env=env)
    assert done.returncode == 2 and "停下：留底目录已存在" in done.stdout and "h6-clear-leftovers.sh" in done.stdout, done.stdout


def test_stops_when_the_env_was_not_copied_back(tmp_path):
    host, app, env, _ = stopped_swap(tmp_path)
    assert_nothing_moved(app, clear(host, env), ".env 还没拷回")


def test_stops_when_the_deploy_files_were_not_copied_back(tmp_path):
    host, app, env, _ = stopped_swap(tmp_path)
    shutil.copy2(leftovers(app)["bak"], app / ".env")              # 只拷回了 .env
    assert_nothing_moved(app, clear(host, env), "部署文件还没拷回")


@pytest.mark.parametrize(("changes", "reason"), [
    ({"containers": {"runtime-api": "tkos/world-ontology-runtime@sha256:" + "f" * 64}}, "runtime-api 跑的不是"),
    ({"containers": {"world-mcp": "tkos/world-ontology-mcp@sha256:" + "f" * 64}}, "world-mcp 跑的不是"),
    ({"containers": {"runtime-worker": "tkos/world-ontology-worker@sha256:" + "f" * 64}}, "runtime-worker 跑的不是"),
    ({"health": "unhealthy"}, "不是 healthy"),
    ({"migrations": "2 0002_y.sql"}, "库已经动了"),
], ids=["api-not-old", "mcp-not-old", "worker-not-old", "unhealthy", "migrated"])
def test_stops_when_services_or_database_are_not_as_before(tmp_path, changes, reason):
    host, app, env, command = stopped_swap(tmp_path)
    assert subprocess.run(["bash", "-c", command], check=False).returncode == 0   # .env 和部署文件都拷回了
    set_state(tmp_path, **changes)
    assert_nothing_moved(app, clear(host, env), reason)


def test_stops_when_the_env_does_not_name_the_previous_release(tmp_path):
    # .env 和 $BAK 相同、但两者都不是换前那一版（$BAK 不是这一趟换前的 .env）：不认
    host, app, env, command = stopped_swap(tmp_path)
    assert subprocess.run(["bash", "-c", command], check=False).returncode == 0
    other = OLD_ENV.replace(PREV_RUNTIME, "tkos/ontology-runtime:world-02-20261110.1-amd64")
    for path in (app / ".env", leftovers(app)["bak"]):
        path.write_text(other, encoding="utf-8")
    done = clear(host, env)
    assert done.returncode == 2 and "停下：" in done.stdout and stopped_names(app) == [], done.stdout


def test_clears_after_everything_is_copied_back_and_h6_h1_no_longer_stop_on_them(tmp_path):
    host, app, env, command = stopped_swap(tmp_path)
    assert subprocess.run(["bash", "-c", command], check=False).returncode == 0
    before = leftovers(app)
    bak_text = before["bak"].read_text(encoding="utf-8")
    done = clear(host, env)
    assert done.returncode == 0, done.stdout + done.stderr
    lines = done.stdout.splitlines()
    assert lines[-1] == "LEFTOVERS_CLEARED"
    moved = [line for line in lines if line.startswith("挪了：")]
    assert len(moved) == 3, done.stdout
    for path in before.values():
        assert not path.exists()
        renamed = path.with_name(f"{path.name}.stopped-{NOW}")
        assert renamed.exists() and f"挪了：{path} → {renamed}" in moved
    # 不删：内容原样在改过名的地方
    assert next(app.glob(".env.bak-*.stopped-*")).read_text(encoding="utf-8") == bak_text == OLD_ENV
    snap = next((app / "releases" / "world-02-20261111.2").glob("deployed.stopped-*"))
    assert {name: (snap / name).read_text(encoding="utf-8") for name in OLD_DEPLOY} == OLD_DEPLOY
    # 重跑 h6：不再停在「目标已存在」「留底目录已存在」，走到同一个预检才停
    output, command = stop_at_preflight(host, env)
    assert "已存在" not in output and "换了： compose.yaml db_admin.py db_backup.sh" in output
    # h1 不再报那两条「已存在」（先回退这一趟 h6 改的，再挪开它新留下的）
    assert subprocess.run(["bash", "-c", command], check=False).returncode == 0
    assert clear(host, env, ONE_SECOND_LATER).stdout.splitlines()[-1] == "LEFTOVERS_CLEARED"
    bin_dir = tmp_path / "bin"
    (bin_dir / "curl").write_text(FAKE_CURL, encoding="utf-8")
    (bin_dir / "curl").chmod(0o755)
    h1 = subprocess.run(["bash", str(host / "h1-readonly.sh")], capture_output=True, text=True, check=False,
                        env={**env, "LIVE_OPENAPI": openapi("0.11.0")})
    assert "## 4 上传的构建" in h1.stdout, h1.stdout + h1.stderr
    assert "已存在" not in h1.stdout and "空：" in h1.stdout, h1.stdout


def test_a_second_clear_in_the_same_second_stops_and_moves_nothing(tmp_path):
    host, app, env, command = stopped_swap(tmp_path)
    assert subprocess.run(["bash", "-c", command], check=False).returncode == 0
    assert clear(host, env).returncode == 0
    _, command = stop_at_preflight(host, env)
    assert subprocess.run(["bash", "-c", command], check=False).returncode == 0
    first = stopped_names(app)
    done = clear(host, env)
    assert done.returncode == 2 and done.stdout.splitlines()[-1].endswith(f".stopped-{NOW} 已存在。什么都没挪"), done.stdout
    assert all(p.exists() for p in leftovers(app).values()) and stopped_names(app) == first


def test_nothing_left_is_cleared_without_checking(tmp_path):
    host, _, env = swap_host(tmp_path, NEW_DEPLOY)
    shutil.copy2(KIT / "h6-clear-leftovers.sh", host / "h6-clear-leftovers.sh")
    done = clear(host, env)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "没有上一趟留下的" in done.stdout and done.stdout.splitlines()[-1] == "LEFTOVERS_CLEARED"


def test_the_kit_ships_the_clear_script():
    assert "h6-clear-leftovers.sh" in (KIT / "prepare-kit.sh").read_text(encoding="utf-8")
    assert os.access(KIT / "h6-clear-leftovers.sh", os.X_OK)
