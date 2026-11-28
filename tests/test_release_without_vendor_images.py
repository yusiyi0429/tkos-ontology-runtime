"""2026-11-12 起（本人定）发布不再带 PostgreSQL、MinIO、mc 镜像：备份用的 PG 17 客户端装进 API 镜像，
外接 compose 的 db-backup 改用 API 镜像，离线包只带 runtime、worker 两个镜像和外接版部署文件。
2026-11-17 起（本人 11/16 定）API 镜像多一个名字 tkos/world-ontology-mcp，只有 world-mcp 用：仍是两个镜像、两个组件，
别名记在组件的 aliases 里，docker save 带上它。不需要数据库，也不起容器（docker 用假的）。"""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
RELEASE = ROOT / "deploy" / "offline-release"
DOCKERFILE = (ROOT / "Dockerfile").read_text(encoding="utf-8")
EXTERNAL = yaml.safe_load((RELEASE / "compose.external.yaml").read_text(encoding="utf-8"))
EXTERNAL_TEXT = (RELEASE / "compose.external.yaml").read_text(encoding="utf-8")
TEMPLATE = RELEASE / "external.env.example"
LEGACY = re.compile(r"^(DATABASE_URL|MIGRATION_DATABASE_URL|DATABASE_EXPECTED_[A-Z_]+|POSTGRES_ADMIN_[A-Z_]+|"
                    r"POSTGRES_OWNER_[A-Z_]+|POSTGRES_APP_USER|POSTGRES_APP_PASSWORD|POSTGRES_DB|POSTGRES_IMAGE|"
                    r"MINIO_[A-Z_]+|TKOS_OBJECT_STORE_[A-Z_]+)$")


def load(name: str):
    spec = importlib.util.spec_from_file_location(f"offline_{name}", RELEASE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def stage(name: str) -> str:
    """Dockerfile 里某个 FROM … AS <name> 段的正文（到下一个 FROM 为止）。"""
    match = re.search(rf"^FROM [^\n]+ AS {name}\n(.*?)(?=^FROM |\Z)", DOCKERFILE, re.MULTILINE | re.DOTALL)
    assert match, name
    return match.group(0)


def test_the_pg_client_comes_from_a_pinned_image_and_only_into_the_api_image():
    assert re.search(r"^FROM pgvector/pgvector:pg17@sha256:[0-9a-f]{64} AS pgclient$", DOCKERFILE, re.MULTILINE)
    source = stage("pgclient")
    for program in ("pg_dump", "pg_restore", "psql"):
        assert program in source
    assert "apt-get" not in DOCKERFILE  # 不装整个包
    runtime = stage("runtime")
    assert "COPY --from=pgclient /out/ /" in runtime
    assert "(PostgreSQL) 17\\." in runtime  # 构建时核三个程序能跑、主版本 17
    assert "pgclient" not in stage("worker") and "pgclient" not in stage("runtime-base")


def test_db_backup_runs_on_the_api_image_and_no_service_needs_a_postgres_image():
    assert EXTERNAL["services"]["db-backup"]["image"] == "${RUNTIME_API_IMAGE}"
    assert "POSTGRES_CLIENT_IMAGE" not in EXTERNAL_TEXT
    images = {service["image"] for service in EXTERNAL["services"].values()}
    assert images == {"${RUNTIME_API_IMAGE}", "${RUNTIME_WORKER_IMAGE}", "${WORLD_MCP_IMAGE:-${RUNTIME_API_IMAGE}}"}
    prod_env = (ROOT / "deploy/world-02/tkos-prod-world-ontology.env.example").read_text(encoding="utf-8")
    assert "POSTGRES_CLIENT_IMAGE" not in prod_env


def test_the_offline_bundle_has_only_the_two_runtime_images_and_the_external_files():
    bundle, verifier, prepare = load("build_bundle"), load("verify_bundle"), load("prepare_images")
    assert bundle.COMPONENTS == verifier.COMPONENTS == set(prepare.RUNTIME_COMPONENTS) == {"runtime_api", "runtime_worker"}
    assert not hasattr(prepare, "VENDOR_REPOSITORIES")
    assert bundle.DEPLOY_FILES == {"external.env.example", "README.md", "compose.external.yaml", "db_admin.py",
                                   "db_backup.sh", "fill_env_passwords.py", "start-external.sh", "verify_bundle.py"}
    assert all((RELEASE / name).is_file() for name in bundle.DEPLOY_FILES)
    assert bundle.ENV_TEMPLATE == "external.env.example"
    plan = json.loads((RELEASE / "images.json").read_text(encoding="utf-8"))
    assert plan == {"schema_version": "tkos.offline-images/2", "release": plan["release"]}
    assert re.fullmatch(r"v\d+\.\d+\.\d+", plan["release"])


def test_the_bundle_env_template_covers_the_external_compose_with_standard_names_only():
    env = dict(line.split("=", 1) for line in TEMPLATE.read_text(encoding="utf-8").splitlines()
               if line and not line.startswith("#"))
    used = set(re.findall(r"(?<!\$)\$\{([A-Z_]+)(?::?[-?+][^}]*)?\}", EXTERNAL_TEXT))
    assert used <= set(env), sorted(used - set(env))
    assert [name for name in env if LEGACY.match(name)] == []
    assert env["RUNTIME_API_IMAGE"] == "tkos/world-ontology-runtime:__RELEASE__-__ARCH__"
    assert env["RUNTIME_WORKER_IMAGE"] == "tkos/world-ontology-worker:__RELEASE__-__ARCH__"
    assert env["WORLD_MCP_IMAGE"] == "tkos/world-ontology-mcp:__RELEASE__-__ARCH__"
    assert env["TARGET_ARCH"] == "__ARCH__"
    # 一个具体实例的值不进通用模板：主机、库名、租户都留占位
    assert all("CHANGE_ME_" in env[key] for key in ("POSTGRES_EXPECTED_HOST", "POSTGRES_EXPECTED_DB", "MEMORY_TENANT",
                                                    "OBJECT_STORE_ENDPOINT", "OBJECT_STORE_BUCKET"))
    admin = load("db_admin")
    for kind in ("app", "migration", "backup"):
        expected = {"host": "db.example", "port": "5432", "dbname": "tkos_example", "user": f"tkos_example_{kind}"}
        url = env[f"POSTGRES_{kind.upper()}_URL"].replace(f"CHANGE_ME_{kind.upper()}_ROLE", expected["user"]).replace(
            f"CHANGE_ME_{kind.upper()}_PASSWORD", "Synthetic123").replace("CHANGE_ME_DB_HOST", "db.example").replace(
            "CHANGE_ME_DB_NAME", "tkos_example")
        assert admin.url_problems(kind, url, expected) == []


# ---- world-mcp 的名字：prepare_images 打上、build_bundle 核过并带进包、包里的 .env 样例引用的正好是包里的 ----------

FAKE_DOCKER = """#!/usr/bin/env python3
# 照 Dockerfile 的接法造镜像：buildx build 记下每个 --tag 指向哪个镜像（runtime 的 id 全是 a，worker 的全是 b）、
# 标签里的版本与提交、--build-arg WORLD_BUILD 写进的 TKOS_WORLD_BUILD（没传就是空的）与构建上下文；
# image inspect（按名字或 名字@id）、tag、save 与核 0.2 材料的 run 都按它答；别的退出 9
import hashlib, json, os, sys
path = os.environ["FAKE_STATE"]
state = json.load(open(path, encoding="utf-8"))
args = sys.argv[1:]


def resolve(name):
    tag, _, digest = name.partition("@")
    image_id = state["tags"].get(tag)
    return image_id if image_id and digest in ("", image_id) else None


if args[:2] == ["buildx", "build"]:
    image_id = "sha256:" + ("a" if args[args.index("--target") + 1] == "runtime" else "b") * 64
    built = dict(args[i + 1].split("=", 1) for i, a in enumerate(args) if a == "--build-arg")
    state["labels"][image_id] = {"org.opencontainers.image.version": built["VERSION"],
                                 "org.opencontainers.image.revision": built["VCS_REF"]}
    state.setdefault("env", {})[image_id] = ["TKOS_WORLD_BUILD=" + built.get("WORLD_BUILD", "")]
    state["tags"].update({args[i + 1]: image_id for i, a in enumerate(args) if a == "--tag"})
    state["context"] = args[-1]
    json.dump(state, open(path, "w", encoding="utf-8"))
elif args[:2] == ["image", "inspect"] and resolve(args[2]):
    image_id = resolve(args[2])
    print(image_id if "--format" in args else json.dumps([{
        "Id": image_id, "Os": "linux", "Architecture": state["arch"],
        "Config": {"Labels": state["labels"][image_id], "Env": state.get("env", {}).get(image_id, [])}}]))
elif args[:1] == ["tag"] and resolve(args[1]):
    state["tags"][args[2]] = resolve(args[1])
    json.dump(state, open(path, "w", encoding="utf-8"))
elif args[:1] == ["run"] and "-c" in args:  # 镜像里的 /opt/tkos/docs 就是构建上下文的 docs
    inside = args[args.index("-c") + 2:]
    print(json.dumps({"docs": {p: hashlib.sha256(open(os.path.join(state["context"], p.removeprefix("/opt/tkos/")),
                                                      "rb").read()).hexdigest() for p in inside},
                      "world_0_2_supported": True}))
elif args[:1] == ["save"] and all(resolve(name) for name in args[1:]):
    print("fake image archive")
else:
    sys.exit(9 if args[:2] != ["image", "inspect"] else 1)
"""
SOURCE_REF = "1" * 40


def fake_docker(tmp_path: Path, monkeypatch, arch: str) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "docker").write_text(FAKE_DOCKER, encoding="utf-8")
    (bin_dir / "docker").chmod(0o755)
    state = tmp_path / "docker-state.json"
    state.write_text(json.dumps({"arch": arch, "tags": {}, "labels": {}}), encoding="utf-8")
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_STATE", str(state))
    return state


def prepared_image_set(tmp_path: Path, monkeypatch, arch: str = "arm64") -> tuple[Path, str]:
    """用假 docker 跑一次 prepare_images.py，返回它写的镜像清单与发布号。"""
    fake_docker(tmp_path, monkeypatch, arch)
    release = json.loads((RELEASE / "images.json").read_text(encoding="utf-8"))["release"]
    source = tmp_path / "source"
    source.mkdir()
    (source / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    wheels = tmp_path / "wheelhouse"
    wheels.mkdir()
    (wheels / "wheelhouse-manifest.json").write_text(json.dumps(
        {"architecture": arch, "release": release, "source_ref": SOURCE_REF}), encoding="utf-8")
    output = tmp_path / "image-set.json"
    done = subprocess.run([sys.executable, str(RELEASE / "prepare_images.py"), "--release", release, "--arch", arch,
                           "--source-ref", SOURCE_REF, "--source-dir", str(source), "--wheelhouse", str(wheels),
                           "--output", str(output)], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stdout + done.stderr
    return output, release


def test_the_api_image_gets_the_world_mcp_name_and_the_bundle_carries_it(tmp_path, monkeypatch):
    path, release = prepared_image_set(tmp_path, monkeypatch)
    image_set = json.loads(path.read_text(encoding="utf-8"))
    runtime, worker = image_set["images"]["runtime_api"], image_set["images"]["runtime_worker"]
    assert set(image_set["images"]) == {"runtime_api", "runtime_worker"}           # 仍是两个组件
    assert runtime["tag"] == f"tkos/world-ontology-runtime:{release}-arm64"
    assert runtime["aliases"] == [f"tkos/world-ontology-mcp:{release}-arm64"] and worker["aliases"] == []
    bundle = load("build_bundle")
    bundle.validate_image_set(path, release, SOURCE_REF, "arm64")
    tags = bundle.bundle_tags(image_set)
    assert sorted(tags) == sorted([runtime["tag"], *runtime["aliases"], worker["tag"]])
    rendered = bundle.env_template(TEMPLATE.read_text(encoding="utf-8"), release, "arm64", tags)
    assert f"WORLD_MCP_IMAGE=tkos/world-ontology-mcp:{release}-arm64\n" in rendered
    assert "__RELEASE__" not in rendered and "__ARCH__" not in rendered


def test_the_bundle_refuses_an_image_set_whose_world_mcp_name_is_missing_or_elsewhere(tmp_path, monkeypatch):
    path, release = prepared_image_set(tmp_path, monkeypatch)
    image_set = json.loads(path.read_text(encoding="utf-8"))
    bundle = load("build_bundle")
    alias = image_set["images"]["runtime_api"]["aliases"][0]
    with pytest.raises(RuntimeError, match="ENV_TEMPLATE_IMAGES_MISMATCH"):     # v0.12.1 那样没有别名的镜像清单
        bundle.env_template(TEMPLATE.read_text(encoding="utf-8"), release, "arm64",
                            [tag for tag in bundle.bundle_tags(image_set) if tag != alias])
    missing = json.loads(path.read_text(encoding="utf-8"))
    del missing["images"]["runtime_api"]["aliases"]
    (tmp_path / "missing.json").write_text(json.dumps(missing), encoding="utf-8")
    with pytest.raises(RuntimeError, match="IMAGE_SET_ALIASES_INVALID"):
        bundle.validate_image_set(tmp_path / "missing.json", release, SOURCE_REF, "arm64")
    state_path = Path(os.environ["FAKE_STATE"])
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["tags"][alias] = "sha256:" + "b" * 64                                    # 这个名字在本机指向了 worker 镜像
    state_path.write_text(json.dumps(state), encoding="utf-8")
    with pytest.raises(RuntimeError, match="IMAGE_SET_LOCAL_MISMATCH:runtime_api"):
        bundle.validate_image_set(path, release, SOURCE_REF, "arm64")


def run_db_backup(tmp_path: Path, operation: str, clients: tuple[str, ...]) -> subprocess.CompletedProcess:
    """在只放了 grep、tr 和 clients 几个假客户端的 PATH 下跑 db_backup.sh。假 psql 什么都不输出，等于连不上库。"""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for tool in ("grep", "tr"):
        os.symlink(shutil.which(tool), bin_dir / tool)
    for program in clients:
        (bin_dir / program).write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        (bin_dir / program).chmod(0o755)
    env = {"PATH": str(bin_dir), "POSTGRES_EXPECTED_HOST": "db.example", "POSTGRES_EXPECTED_PORT": "5432",
           "POSTGRES_EXPECTED_DB": "tkos_example", "POSTGRES_EXPECTED_ROLE_BACKUP": "tkos_example_backup",
           "POSTGRES_BACKUP_URL": "postgresql://tkos_example_backup:Synthetic123@db.example:5432/tkos_example"}
    return subprocess.run(["/bin/sh", str(RELEASE / "db_backup.sh"), operation], capture_output=True, text=True,
                          check=False, env=env)


@pytest.mark.parametrize(("operation", "clients", "problem"), [
    # 新部署文件配了不带 PG 客户端的旧 API 镜像：说缺哪个，不报成连不上
    ("check", (), {"problem": "backup_client_missing", "missing": "psql"}),
    ("psql", (), {"problem": "backup_client_missing", "missing": "psql"}),
    ("dump", ("psql",), {"problem": "backup_client_missing", "missing": "pg_dump pg_restore openssl"}),
    # 客户端都在、库连不上，照旧是 backup_connect
    ("check", ("psql",), {"problem": "backup_connect"}),
    ("dump", ("psql", "pg_dump", "pg_restore"), {"problem": "backup_client_missing", "missing": "openssl"}),  # 加密要它
    ("dump", ("psql", "pg_dump", "pg_restore", "openssl"), {"problem": "backup_connect"}),
])
def test_db_backup_says_which_pg_client_is_missing_before_connecting(tmp_path, operation, clients, problem):
    done = run_db_backup(tmp_path, operation, clients)
    assert done.returncode == 2, done.stdout + done.stderr
    assert json.loads(done.stdout) == {"ok": False, "operation": operation, **problem}
