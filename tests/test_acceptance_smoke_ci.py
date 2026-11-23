"""验收冒烟按改动路径、每晚与手动进 CI：push 与 pull_request 的触发路径是同一份，盖住验收在源码之外读的文件；每个随 PR
跑的工作流都列在 automerge 的 workflow_run 里、能被手动触发，合并后才能在 main 上补跑。不需要数据库，也不跑验收。"""
from __future__ import annotations

from fnmatch import fnmatch
import glob
from pathlib import Path
import re

import yaml

from acceptance.isolated_db import database as isolated_db
from acceptance.runtime import infra
from acceptance.world_v03 import fixture as world_v03_fixture
from acceptance.world_v03.run import FROZEN

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
SMOKE = WORKFLOWS / "acceptance-smoke.yml"


def triggers(path: Path) -> dict:
    workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
    return workflow.get("on") or workflow[True]        # YAML 1.1 把 on 读成 True


def smoke_paths() -> list[str]:
    return triggers(SMOKE)["pull_request"]["paths"]


def test_push_and_pull_request_trigger_on_the_same_paths_and_it_also_runs_nightly_and_by_hand():
    on = triggers(SMOKE)
    assert on["push"] == {"branches": ["main"], "paths": smoke_paths()}
    assert len(smoke_paths()) == len(set(smoke_paths()))
    assert "workflow_dispatch" in on
    assert [entry["cron"] for entry in on["schedule"]] == ["17 18 * * *"]


def test_every_trigger_path_matches_a_file_in_the_repository():
    assert [path for path in smoke_paths() if not glob.glob(path, root_dir=ROOT, recursive=True)] == []


def test_the_files_the_acceptance_reads_outside_its_directory_are_trigger_paths():
    read = [*FROZEN, *(str(path.relative_to(ROOT)) for path in (
        world_v03_fixture.CONTRACT, world_v03_fixture.REGISTRY, world_v03_fixture.SUPPORT, world_v03_fixture.SUPPORT_02,
        infra.RELEASE_DB_ADMIN, isolated_db.RELEASE_DB_ADMIN, ROOT / "uv.lock", ROOT / "pyproject.toml",
        ROOT / "src/memory_service_app/migrations/0041_world_v03.sql"))]
    assert all((ROOT / path).is_file() for path in read)
    assert [path for path in read if not any(fnmatch(path, pattern) for pattern in smoke_paths())] == []


def test_the_stack_images_and_the_ci_replacements_are_pinned_by_digest():
    pinned = re.compile(r"[a-z0-9./-]+@sha256:[0-9a-f]{64}")
    compose = (ROOT / "acceptance/runtime/compose.yaml").read_text(encoding="utf-8")
    images = re.findall(r"^\s+image: (\S+)$", compose, re.MULTILINE)
    defaults = [re.fullmatch(r"\$\{(\w+):-(\S+)\}", image) for image in images]
    assert len(images) == 3
    assert [image for image, default in zip(images, defaults) if not pinned.fullmatch(default[2] if default else image)] == []
    overrides = yaml.safe_load(SMOKE.read_text(encoding="utf-8"))["jobs"]["smoke"]["env"]
    assert sorted(overrides) == sorted(default[1] for default in defaults if default)
    assert [value for value in overrides.values() if not pinned.fullmatch(value)] == []


def test_every_workflow_that_runs_on_pull_requests_wakes_automerge_and_can_be_rerun_on_main():
    on_pull_request = sorted(
        yaml.safe_load(path.read_text(encoding="utf-8"))["name"] for path in sorted({*WORKFLOWS.glob("*.yml"), *WORKFLOWS.glob("*.yaml")})
        if path.name != "automerge.yml" and "pull_request" in triggers(path))
    assert "acceptance-smoke" in on_pull_request
    assert sorted(triggers(WORKFLOWS / "automerge.yml")["workflow_run"]["workflows"]) == on_pull_request
    assert [path.name for path in sorted({*WORKFLOWS.glob("*.yml"), *WORKFLOWS.glob("*.yaml")})
            if "pull_request" in triggers(path) and "workflow_dispatch" not in triggers(path)] == []
