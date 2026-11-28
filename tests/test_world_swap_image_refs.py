"""外接换版套件的镜像引用（2026-11-12 起的新命名）：新版只认 tkos/world-ontology-*，.env 按 digest 锁定、
11/16 起写成 <仓库>:v<版本>-amd64@sha256:<镜像 id>（docker ps 看得出名字和版本），h6 加载后打上这个标签；
换前那一版（回滚用）按 .env 上现有的写法认，旧名 tkos/ontology-*:world-02-* 也认；h6 停在改 .env、换部署文件那一步时打印的回退命令；
h1 开头的服务版本预检（A18：新包和线上同一个版本号就停）。不需要数据库，也不起容器（docker、curl 用假的）。
2026-11-17 起（本人 11/16 定）world-mcp 用 API 镜像的另一个名字 tkos/world-ontology-mcp：.env 多一行 WORLD_MCP_IMAGE，
换前那一版（20261116.2 及以前的清单没有 images.mcp）没有这一行时，world-mcp 跑的就是 API 那一行。"""
from __future__ import annotations

import gzip
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import time

import pytest

ROOT = Path(__file__).resolve().parents[1]
KIT = ROOT / "deploy" / "world-02" / "external-swap"
_spec = importlib.util.spec_from_file_location("world_swap_image_refs", KIT / "image_refs.py")
refs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(refs)

RUNTIME_ID = "sha256:" + "a" * 64
WORKER_ID = "sha256:" + "b" * 64


VERSION = "0.12.0"
SHOWN_RUNTIME = f"tkos/world-ontology-runtime:v{VERSION}-amd64@{RUNTIME_ID}"
SHOWN_WORKER = f"tkos/world-ontology-worker:v{VERSION}-amd64@{WORKER_ID}"
SHOWN_MCP = f"tkos/world-ontology-mcp:v{VERSION}-amd64@{RUNTIME_ID}"


def new_manifest(path: Path, release: str = "20261112.1", *, version: str | None = VERSION, by_version: bool = False,
                 ids: tuple[str, str] = (RUNTIME_ID, WORKER_ID), mcp: bool = False) -> Path:
    """by_version=False：11/12–11/16 的 build_images.py（标签 <发布号>-amd64、reference <仓库>@<id>，20261116.1 就是它）；
    True：以后的（标签 v<版本>-amd64、reference <仓库>:v<版本>-amd64@<id>）。mcp=True 另有 images.mcp（id 同 runtime），
    同样的标签写法。"""
    images = {}
    roles = [("runtime", "tkos/world-ontology-runtime", ids[0]), ("worker", "tkos/world-ontology-worker", ids[1])]
    for role, repository, image_id in roles + ([("mcp", "tkos/world-ontology-mcp", ids[0])] if mcp else []):
        tag = f"v{version}-amd64" if by_version else f"{release}-amd64"
        images[role] = {"tag": f"{repository}:{tag}", "id": image_id,
                        "reference": f"{repository}:{tag}@{image_id}" if by_version else f"{repository}@{image_id}",
                        "architecture": "amd64", "version": version}
    manifest = {"schema_version": "tkos.world-ontology-build/3", "release": release,
                "tag": f"{release}-amd64", "architecture": "amd64", "images": images}
    if version is not None:
        manifest["version"] = version
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return path


def legacy_manifest(path: Path, release: str = "20261111.2") -> Path:
    """11/11 那版 build_images.py 写的清单（tkos.world-02-build/2），线上现在跑的就是它。"""
    images = {role: {"tag": f"tkos/ontology-{role}:world-02-{release}-amd64", "id": image_id, "architecture": "amd64"}
              for role, image_id in (("runtime", RUNTIME_ID), ("worker", WORKER_ID))}
    path.write_text(json.dumps({"schema_version": "tkos.world-02-build/2", "release": release,
                                "tag": f"world-02-{release}-amd64", "architecture": "amd64", "images": images}),
                    encoding="utf-8")
    return path


@pytest.mark.parametrize("by_version", [False, True], ids=["release-tagged-build", "version-tagged-build"])
def test_the_new_release_is_pinned_by_digest_and_shown_with_its_version(tmp_path, by_version):
    # 11/16 本人定：.env 写 <仓库>:v<版本>-<架构>@sha256:<镜像 id>，不带内部构建号；两种构建清单写出来的一样
    manifest = str(new_manifest(tmp_path / "m.json", by_version=by_version))
    assert refs.reference(manifest, "20261112.1", "runtime", allow_legacy=False) == SHOWN_RUNTIME
    assert refs.reference(manifest, "20261112.1", "worker", allow_legacy=False) == SHOWN_WORKER


@pytest.mark.parametrize("version", [None, "", "0.12", "v0.12.0", "0.12.0-rc1", 12])
def test_a_new_release_without_a_plain_version_is_refused(tmp_path, version):
    path = new_manifest(tmp_path / "m.json")
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["version"] = version
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(refs.Refused, match="version"):
        refs.reference(str(path), "20261112.1", "runtime", allow_legacy=False)


def test_a_new_release_under_the_old_name_is_refused(tmp_path):
    manifest = str(legacy_manifest(tmp_path / "m.json", "20261112.1"))
    with pytest.raises(refs.Refused, match="旧名"):
        refs.reference(manifest, "20261112.1", "runtime", allow_legacy=False)


def test_the_previous_release_may_still_carry_the_old_name(tmp_path):
    legacy = str(legacy_manifest(tmp_path / "old.json"))
    assert refs.reference(legacy, "20261111.2", "runtime", allow_legacy=True) == \
        "tkos/ontology-runtime:world-02-20261111.2-amd64"
    assert refs.reference(legacy, "20261111.2", "worker", allow_legacy=True) == \
        "tkos/ontology-worker:world-02-20261111.2-amd64"
    current = str(new_manifest(tmp_path / "new.json"))
    assert refs.reference(current, "20261112.1", "runtime", allow_legacy=True) == f"tkos/world-ontology-runtime@{RUNTIME_ID}"
    no_version = str(new_manifest(tmp_path / "nov.json", version=None))
    assert refs.reference(no_version, "20261112.1", "runtime", allow_legacy=True) == f"tkos/world-ontology-runtime@{RUNTIME_ID}"


@pytest.mark.parametrize(("on_env", "by_version", "expected"), [
    # 今晚：线上 .env 是 11/12–11/16 换上的 <仓库>@<id>
    (f"tkos/world-ontology-runtime@{RUNTIME_ID}", False, f"tkos/world-ontology-runtime@{RUNTIME_ID}"),
    # 下一次：线上 .env 是今晚换上的 <仓库>:v<版本>-amd64@<id>，构建清单还是 20261116.1 那种
    (SHOWN_RUNTIME, False, SHOWN_RUNTIME),
    (SHOWN_RUNTIME, True, SHOWN_RUNTIME),
    # 对不上（镜像 id 不同、标签版本不同、只写标签）：给清单原样的 reference，后面的比对会报停
    (f"tkos/world-ontology-runtime@sha256:{'c' * 64}", False, f"tkos/world-ontology-runtime@{RUNTIME_ID}"),
    (f"tkos/world-ontology-runtime:v0.11.1-amd64@{RUNTIME_ID}", False, f"tkos/world-ontology-runtime@{RUNTIME_ID}"),
    ("tkos/world-ontology-runtime:20261112.1-amd64", True, SHOWN_RUNTIME),
])
def test_the_previous_release_is_taken_as_written_on_the_env(tmp_path, on_env, by_version, expected):
    manifest = str(new_manifest(tmp_path / "m.json", by_version=by_version))
    env = env_file(tmp_path / ".env", on_env, SHOWN_WORKER)
    assert refs.reference(manifest, "20261112.1", "runtime", allow_legacy=True, env_path=str(env)) == expected
    assert refs.reference(manifest, "20261112.1", "runtime", allow_legacy=True, env_path=str(tmp_path / "none")) == \
        (SHOWN_RUNTIME if by_version else f"tkos/world-ontology-runtime@{RUNTIME_ID}")


@pytest.mark.parametrize("change", [
    lambda m: m.update(release="20261112.2"),
    lambda m: m.update(architecture="arm64"),
    lambda m: m["images"]["runtime"].update(tag="tkos/world-ontology-runtime:world-02-20261112.1-amd64"),
    lambda m: m["images"]["runtime"].update(tag="tkos/world-ontology-runtime:20261112.1-2195811-amd64"),
    lambda m: m["images"]["runtime"].update(id="sha256:abc"),
    lambda m: m["images"]["runtime"].update(reference="tkos/world-ontology-runtime:20261112.1-amd64"),
    lambda m: m["images"]["runtime"].update(tag="tkos/ontology-runtime-x:20261112.1-amd64"),
    lambda m: m["images"].pop("runtime"),
    lambda m: m["images"]["runtime"].update(tag="tkos/world-ontology-runtime:v0.12.0-amd64"),   # 标签换了、reference 没跟
    lambda m: m["images"]["runtime"].update(tag="tkos/world-ontology-runtime:v0.11.1-amd64",
                                            reference=f"tkos/world-ontology-runtime:v0.11.1-amd64@{RUNTIME_ID}"),
    lambda m: m["images"]["runtime"].update(tag="tkos/world-ontology-runtime:v0.12.0-arm64",
                                            reference=f"tkos/world-ontology-runtime:v0.12.0-arm64@{RUNTIME_ID}"),
])
def test_a_manifest_that_does_not_match_is_refused(tmp_path, change):
    path = new_manifest(tmp_path / "m.json")
    manifest = json.loads(path.read_text(encoding="utf-8"))
    change(manifest)
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(refs.Refused):
        refs.reference(str(path), "20261112.1", "runtime", allow_legacy=True)


def test_a_missing_manifest_is_refused(tmp_path):
    with pytest.raises(refs.Refused, match="读不了"):
        refs.reference(str(tmp_path / "none.json"), "20261112.1", "runtime", allow_legacy=True)


def env_file(path: Path, api: str, worker: str, mcp: str | None = None) -> Path:
    path.write_text(f"COMPOSE_PROJECT_NAME=tkos-prod-world-ontology\n# RUNTIME_API_IMAGE=注释不算\n"
                    f"RUNTIME_API_IMAGE={api}\nRUNTIME_WORKER_IMAGE={worker}\n"
                    + (f"WORLD_MCP_IMAGE={mcp}\n" if mcp is not None else ""), encoding="utf-8")
    return path


WANTED = {"runtime": SHOWN_RUNTIME, "worker": SHOWN_WORKER, "mcp": SHOWN_MCP}


def test_the_env_must_pin_the_new_release_by_digest_under_its_version_tag(tmp_path):
    api, worker, mcp = SHOWN_RUNTIME, SHOWN_WORKER, SHOWN_MCP
    assert refs.env_problems(str(env_file(tmp_path / ".env", api, worker, mcp)), WANTED) == []
    by_tag = env_file(tmp_path / "tag.env", "tkos/world-ontology-runtime:v0.12.0-amd64", worker, mcp)
    assert refs.env_problems(str(by_tag), WANTED) == [
        "RUNTIME_API_IMAGE 不是 tkos/world-ontology-runtime:v<版本>-amd64@sha256:<镜像 id>：tkos/world-ontology-runtime:v0.12.0-amd64"]
    for i, wrong in enumerate((f"tkos/world-ontology-runtime@{RUNTIME_ID}",                      # 11/12–11/16 的写法
                               f"tkos/world-ontology-runtime:20261112.1-amd64@{RUNTIME_ID}",     # 带内部构建号
                               f"tkos/world-ontology-runtime:v0.12.0-arm64@{RUNTIME_ID}",
                               f"tkos/ontology-runtime:v0.12.0-amd64@{RUNTIME_ID}")):
        problems = refs.env_problems(str(env_file(tmp_path / f"wrong{i}.env", wrong, worker, mcp)), WANTED)
        assert problems == [f"RUNTIME_API_IMAGE 不是 tkos/world-ontology-runtime:v<版本>-amd64@sha256:<镜像 id>：{wrong}"]
    other = env_file(tmp_path / "other.env", api, f"tkos/world-ontology-worker:v0.12.0-amd64@sha256:{'c' * 64}", mcp)
    assert refs.env_problems(str(other), WANTED)[0].startswith("RUNTIME_WORKER_IMAGE 不是这一版")
    older = env_file(tmp_path / "older.env", api, f"tkos/world-ontology-worker:v0.11.1-amd64@{WORKER_ID}", mcp)
    assert refs.env_problems(str(older), WANTED)[0].startswith("RUNTIME_WORKER_IMAGE 不是这一版")
    twice = tmp_path / "twice.env"
    twice.write_text(env_file(tmp_path / "x.env", api, worker, mcp).read_text() + f"RUNTIME_API_IMAGE={api}\n",
                     encoding="utf-8")
    assert refs.env_problems(str(twice), WANTED) == ["RUNTIME_API_IMAGE 有 2 行"]


@pytest.mark.parametrize(("mcp", "problem"), [
    (None, "WORLD_MCP_IMAGE 有 0 行"),                                       # 新版 .env 必须有恰好一行
    (SHOWN_RUNTIME, f"WORLD_MCP_IMAGE 不是 tkos/world-ontology-mcp:v<版本>-amd64@sha256:<镜像 id>：{SHOWN_RUNTIME}"),
    (f"tkos/world-ontology-mcp@{RUNTIME_ID}",
     f"WORLD_MCP_IMAGE 不是 tkos/world-ontology-mcp:v<版本>-amd64@sha256:<镜像 id>：tkos/world-ontology-mcp@{RUNTIME_ID}"),
    (f"tkos/world-ontology-mcp:v0.12.0-amd64@{WORKER_ID}", "WORLD_MCP_IMAGE 不是这一版"),
])
def test_the_env_must_name_world_mcp_on_its_own_line(tmp_path, mcp, problem):
    problems = refs.env_problems(str(env_file(tmp_path / ".env", SHOWN_RUNTIME, SHOWN_WORKER, mcp)), WANTED)
    assert len(problems) == 1 and problems[0].startswith(problem), problems
    twice = tmp_path / "twice.env"
    twice.write_text(env_file(tmp_path / "x.env", SHOWN_RUNTIME, SHOWN_WORKER, SHOWN_MCP).read_text()
                     + f"WORLD_MCP_IMAGE={SHOWN_MCP}\n", encoding="utf-8")
    assert refs.env_problems(str(twice), WANTED) == ["WORLD_MCP_IMAGE 有 2 行"]


@pytest.mark.parametrize("by_version", [False, True], ids=["release-tagged-build", "version-tagged-build"])
def test_world_mcp_is_the_runtime_image_under_its_own_name(tmp_path, by_version):
    manifest = str(new_manifest(tmp_path / "m.json", by_version=by_version, mcp=True))
    assert refs.reference(manifest, "20261112.1", "mcp", allow_legacy=False) == SHOWN_MCP


def test_a_new_release_without_the_world_mcp_name_is_refused(tmp_path):
    manifest = str(new_manifest(tmp_path / "m.json", by_version=True))
    with pytest.raises(refs.Refused, match="images.mcp"):
        refs.reference(manifest, "20261112.1", "mcp", allow_legacy=False)


def test_a_world_mcp_name_on_another_image_is_refused(tmp_path):
    path = new_manifest(tmp_path / "m.json", by_version=True, mcp=True)
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["images"]["mcp"].update(id=WORKER_ID, reference=f"tkos/world-ontology-mcp:v{VERSION}-amd64@{WORKER_ID}")
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(refs.Refused, match="runtime"):
        refs.reference(str(path), "20261112.1", "mcp", allow_legacy=False)


@pytest.mark.parametrize(("mcp_in_manifest", "on_env", "expected"), [
    # 下一次换版（20261116.2 → v0.12.2）：换前清单没有 images.mcp，.env 没有这一行，world-mcp 跑的就是 API 那一行
    (False, None, SHOWN_RUNTIME),
    (False, "", SHOWN_RUNTIME),                                        # 空着的一行，compose 也用 API 那一行
    (True, None, SHOWN_RUNTIME),                                       # 有别名、但 .env 没写它：照样跑 API 那一行
    # 再下一次：换前那一版有 images.mcp，.env 上就是它
    (True, SHOWN_MCP, SHOWN_MCP),
    # 对不上（镜像 id 不同）：给清单原样的 reference，后面的比对会报停
    (True, f"tkos/world-ontology-mcp:v{VERSION}-amd64@{WORKER_ID}", SHOWN_MCP),
])
def test_the_previous_world_mcp_is_what_it_runs_now(tmp_path, mcp_in_manifest, on_env, expected):
    manifest = str(new_manifest(tmp_path / "m.json", by_version=True, mcp=mcp_in_manifest))
    env = env_file(tmp_path / ".env", SHOWN_RUNTIME, SHOWN_WORKER, on_env)
    assert refs.reference(manifest, "20261112.1", "mcp", allow_legacy=True, env_path=str(env)) == expected


def test_the_previous_world_mcp_of_an_old_named_release_is_its_api_tag(tmp_path):
    legacy = str(legacy_manifest(tmp_path / "old.json"))
    legacy_api = "tkos/ontology-runtime:world-02-20261111.2-amd64"
    env = env_file(tmp_path / ".env", legacy_api, "tkos/ontology-worker:world-02-20261111.2-amd64")
    assert refs.reference(legacy, "20261111.2", "mcp", allow_legacy=True, env_path=str(env)) == legacy_api
    assert refs.reference(legacy, "20261111.2", "mcp", allow_legacy=True) == legacy_api
    with_mcp = str(new_manifest(tmp_path / "m.json", by_version=True, mcp=True))
    assert refs.reference(with_mcp, "20261112.1", "mcp", allow_legacy=True) == SHOWN_MCP


def test_the_cli_prints_only_the_reference_and_fails_with_a_reason(tmp_path):
    manifest = str(new_manifest(tmp_path / "m.json", mcp=True))
    ok = subprocess.run(["python3", str(KIT / "image_refs.py"), "new", manifest, "20261112.1", "worker"],
                        capture_output=True, text=True, check=False)
    assert (ok.returncode, ok.stdout, ok.stderr) == (0, f"{SHOWN_WORKER}\n", "")
    mcp = subprocess.run(["python3", str(KIT / "image_refs.py"), "new", manifest, "20261112.1", "mcp"],
                         capture_output=True, text=True, check=False)
    assert (mcp.returncode, mcp.stdout, mcp.stderr) == (0, f"{SHOWN_MCP}\n", "")
    env = str(env_file(tmp_path / ".env", SHOWN_RUNTIME, SHOWN_WORKER, SHOWN_MCP))
    checked = subprocess.run(["python3", str(KIT / "image_refs.py"), "env", env, SHOWN_RUNTIME, SHOWN_WORKER, SHOWN_MCP],
                             capture_output=True, text=True, check=False)
    assert (checked.returncode, checked.stderr) == (0, "")
    two = subprocess.run(["python3", str(KIT / "image_refs.py"), "env", env, SHOWN_RUNTIME, SHOWN_WORKER],
                         capture_output=True, text=True, check=False)
    assert two.returncode == 2                                         # 旧的只给两个引用的用法：打用法，不当通过
    legacy = str(legacy_manifest(tmp_path / "old.json", "20261112.1"))
    refused = subprocess.run(["python3", str(KIT / "image_refs.py"), "new", legacy, "20261112.1", "runtime"],
                             capture_output=True, text=True, check=False)
    assert refused.returncode == 1 and refused.stdout == "" and "旧名" in refused.stderr


# ---- lib.sh 怎么接：swap 的新版、换前那版各从哪份清单取，cutover 照旧；按 digest 找镜像的探测 -------------------

def kit(tmp_path: Path, mode: str = "swap") -> Path:
    host = tmp_path / "host"
    host.mkdir()
    for name in ("lib.sh", "image_refs.py"):
        shutil.copy2(KIT / name, host / name)
    app = tmp_path / "app"
    for release, writer in (("20261112.1", lambda p: new_manifest(p, mcp=True)),
                            ("world-02-20261111.2", lambda p: legacy_manifest(p))):
        (app / "releases" / release / "build").mkdir(parents=True)
        writer(app / "releases" / release / "build" / "build-manifest.json")
    (app / ".env").write_text("RUNTIME_HTTP_PORT=8050\nWORLD_MCP_HTTP_PORT=8051\n", encoding="utf-8")
    values = {"MODE": mode, "APP": str(app), "PROJECT": "tkos-prod-world-ontology", "RELEASE": "20261112.1",
              "COMMIT": "0" * 40, "ROWS_BEFORE": "1", "HEAD_BEFORE": "x", "ROWS_AFTER": "1", "HEAD_AFTER": "x",
              "TABLES_AFTER": "1", "FORCED_AFTER": "1", "OPENAPI_VERSION": "0.10.0", "BASELINE_FINGERPRINT": "f"}
    if mode == "swap":
        values |= {"PREV_RELEASE": "20261111.2", "PREV_BUILD": "$APP/releases/world-02-20261111.2/build",
                   "BUILD": "$APP/releases/$RELEASE/build"}
    (host / "kit.env").write_text("".join(f"{k}={v}\n" for k, v in values.items()), encoding="utf-8")
    return host


def source_lib(host: Path, script: str, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", "-c", f'set -euo pipefail; . "{host}/lib.sh"; {script}'],
                          capture_output=True, text=True, check=False, env=env)


def test_lib_takes_the_new_reference_from_build_and_the_rollback_one_from_prev_build(tmp_path):
    done = source_lib(kit(tmp_path),
                      'printf "%s\\n" "$RUNTIME_NEW" "$WORKER_NEW" "$MCP_NEW" "$RUNTIME_OLD" "$WORKER_OLD" "$MCP_OLD"')
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.splitlines() == [
        SHOWN_RUNTIME, SHOWN_WORKER, SHOWN_MCP,
        # 旧名那一版没有 world-mcp 的名字，.env 也没有那一行：world-mcp 跑的就是 API 的旧名标签
        "tkos/ontology-runtime:world-02-20261111.2-amd64", "tkos/ontology-worker:world-02-20261111.2-amd64",
        "tkos/ontology-runtime:world-02-20261111.2-amd64"]


def test_lib_takes_the_rollback_reference_as_written_on_the_live_env(tmp_path):
    # 今晚的情形：换前那一版是 11/12 以后的新命名构建，线上 .env 是 <仓库>@<镜像 id>
    host = kit(tmp_path)
    prev_ids = ("sha256:" + "c" * 64, "sha256:" + "d" * 64)
    new_manifest(tmp_path / "app" / "releases" / "world-02-20261111.2" / "build" / "build-manifest.json", "20261111.2",
                 version="0.11.1", ids=prev_ids)
    env = tmp_path / "app" / ".env"
    env.write_text(env.read_text(encoding="utf-8") + f"RUNTIME_API_IMAGE=tkos/world-ontology-runtime@{prev_ids[0]}\n"
                   f"RUNTIME_WORKER_IMAGE=tkos/world-ontology-worker:v0.11.1-amd64@{prev_ids[1]}\n", encoding="utf-8")
    done = source_lib(host, 'printf "%s\\n" "$RUNTIME_OLD" "$WORKER_OLD"')
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.splitlines() == [f"tkos/world-ontology-runtime@{prev_ids[0]}",
                                        f"tkos/world-ontology-worker:v0.11.1-amd64@{prev_ids[1]}"]


def test_lib_leaves_the_new_reference_empty_when_the_new_build_has_the_old_name(tmp_path):
    host = kit(tmp_path)
    legacy_manifest(tmp_path / "app" / "releases" / "20261112.1" / "build" / "build-manifest.json", "20261112.1")
    done = source_lib(host, 'printf "[%s][%s]\\n" "$RUNTIME_NEW" "$RUNTIME_OLD"')
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout == "[][tkos/ontology-runtime:world-02-20261111.2-amd64]\n"
    assert "旧名" in done.stderr


def test_lib_stops_a_swap_without_prev_build(tmp_path):
    host = kit(tmp_path)
    text = (host / "kit.env").read_text(encoding="utf-8")
    (host / "kit.env").write_text("".join(line + "\n" for line in text.splitlines() if not line.startswith("PREV_BUILD=")),
                                  encoding="utf-8")
    done = source_lib(host, "echo unreachable")
    assert done.returncode == 2 and "swap 要填 PREV_BUILD" in done.stdout


def test_lib_keeps_the_cutover_names(tmp_path):
    done = source_lib(kit(tmp_path, "cutover"),
                      'printf "%s|%s|%s|%s\\n" "$RUNTIME_NEW" "$WORKER_NEW" "$MCP_NEW" "$RUNTIME_OLD"')
    assert done.returncode == 0, done.stdout + done.stderr
    # cutover 的 .env 没有 WORLD_MCP_IMAGE：world-mcp 跑 API 那一行
    assert done.stdout == ("tkos/ontology-runtime:world-02-20261112.1-amd64|tkos/ontology-worker:world-02-20261112.1-amd64|"
                           "tkos/ontology-runtime:world-02-20261112.1-amd64|\n")


FAKE_DOCKER = """#!/bin/sh
# 只认 docker image inspect <引用> --format {{.Id}}：按 KNOWN 里「引用 id」逐行查
[ "$1 $2" = "image inspect" ] || exit 9
while read -r ref id; do [ "$ref" = "$3" ] && { echo "$id"; exit 0; }; done < "$KNOWN"
echo "Error response from daemon: No such image: $3" >&2; exit 1
"""


@pytest.mark.parametrize(("known", "probe", "ok"), [
    # containerd 镜像库：标签和 <仓库>@<镜像 id> 都找得到（11/12 本机实测的行为）
    ([("tkos/ontology-runtime:world-02-20261111.2-amd64", RUNTIME_ID), (f"tkos/ontology-runtime@{RUNTIME_ID}", RUNTIME_ID)],
     "tkos/ontology-runtime:world-02-20261111.2-amd64", True),
    ([(f"tkos/world-ontology-runtime@{RUNTIME_ID}", RUNTIME_ID)], f"tkos/world-ontology-runtime@{RUNTIME_ID}", True),
    ([(SHOWN_RUNTIME, RUNTIME_ID), (f"tkos/world-ontology-runtime@{RUNTIME_ID}", RUNTIME_ID)], SHOWN_RUNTIME, True),
    # graphdriver 镜像库：docker load 之后只有标签，按 digest 找不到
    ([("tkos/ontology-runtime:world-02-20261111.2-amd64", RUNTIME_ID)], "tkos/ontology-runtime:world-02-20261111.2-amd64", False),
    ([], "tkos/ontology-runtime:world-02-20261111.2-amd64", False),
])
def test_digest_lookup_probe(tmp_path, known, probe, ok):
    host = kit(tmp_path)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "docker").write_text(FAKE_DOCKER, encoding="utf-8")
    (bin_dir / "docker").chmod(0o755)
    (tmp_path / "known").write_text("".join(f"{ref} {image_id}\n" for ref, image_id in known), encoding="utf-8")
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "KNOWN": str(tmp_path / "known")}
    done = source_lib(host, f'if digest_lookup_ok "{probe}"; then echo yes; else echo no; fi', env)
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout == ("yes\n" if ok else "no\n")


def test_the_kit_ships_image_refs_and_h6_requires_it():
    assert "image_refs.py" in (KIT / "prepare-kit.sh").read_text(encoding="utf-8")
    assert "image_refs.py fingerprint-tables.sql" in (KIT / "h6-swap.sh").read_text(encoding="utf-8")


@pytest.mark.parametrize("script", ["lib.sh", "h1-readonly.sh", "h2-backup.sh", "h6-swap.sh", "h6-clear-leftovers.sh",
                                    "h7-verify.sh", "prepare-kit.sh"])
def test_kit_scripts_parse(script):
    done = subprocess.run(["bash", "-n", str(KIT / script)], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr


# ---- h6 停在第 2、3 步（改 .env、换部署文件）时的回退提示 ------------------------------------------------------
# 照提示的命令做，.env 和部署文件都要回到换前。只拷回 .env 不够：新部署文件的 db-backup 用 .env 里的 API 镜像，
# 20261111.2 的 API 镜像不带 PG 客户端，h1、h2 都会失败。用假 docker 真跑 h6 的 swap，让它停在预检。

PREV_RUNTIME = "tkos/ontology-runtime:world-02-20261111.2-amd64"
PREV_WORKER = "tkos/ontology-worker:world-02-20261111.2-amd64"
SWAP_COMMIT = "1" * 40

FAKE_DOCKER_FOR_H6 = """#!/usr/bin/env python3
# h6 第 0–3 步用到的几个 docker 子命令，状态在 $FAKE_STATE；别的（stop、up……）一律退出 9
import json, os, sys
state = json.load(open(os.environ["FAKE_STATE"], encoding="utf-8"))
args = sys.argv[1:]
labels = [args[i + 1] for i, a in enumerate(args) if a == "--filter"]
service = [f.rsplit("=", 1)[1] for f in labels if f.startswith("label=com.docker.compose.service=")]
if args[:2] == ["image", "inspect"]:
    if args[2] not in state["images"]:
        sys.exit(1)
    print(state["images"][args[2]] if "--format" in args else "[]")
elif args[:1] == ["load"]:
    sys.stdin.buffer.read()
elif args[:1] == ["tag"]:
    if args[1] not in state["images"].values():
        sys.exit(1)
    state["images"][args[2]] = args[1]
    state.setdefault("tagged", []).append(args[2])
    json.dump(state, open(os.environ["FAKE_STATE"], "w", encoding="utf-8"))
elif args[:1] == ["ps"]:
    print(f"c-{service[0]}" if service else "runtime-api-1 x Up")
elif args[:1] == ["inspect"]:
    print(state["app"] if "working_dir" in args[3] else state.get("health", "healthy") if "Health" in args[3]
          else state["containers"][args[1][2:]])
elif args[:1] == ["compose"] and "config" in args:
    pass
elif args[:1] == ["compose"] and "db-backup" in args:
    print(state["migrations"])
elif args[:1] == ["compose"] and "db-preflight" in args:
    print('{"ok":true}' if state["preflight_ok"] else '{"ok":false,"problem":"synthetic"}')
    sys.exit(0 if state["preflight_ok"] else 1)
else:
    sys.exit(9)
"""

NEW_DEPLOY = {"compose.yaml": "services: {}  # 新版\n", "db_admin.py": "# 新版\n", "db_backup.sh": "# 新版\n"}
OLD_DEPLOY = {name: text.replace("新版", "现行") for name, text in NEW_DEPLOY.items()}
OLD_ENV = (f"COMPOSE_PROJECT_NAME=tkos-prod-world-ontology\nRUNTIME_API_IMAGE={PREV_RUNTIME}\n"
           f"RUNTIME_WORKER_IMAGE={PREV_WORKER}\nRUNTIME_HTTP_PORT=8050\nWORLD_MCP_HTTP_PORT=8051\n")


def tar_gz(path: Path, files: dict[str, str]) -> None:
    with tarfile.open(path, "w:gz") as archive:
        for name, text in files.items():
            data = text.encode("utf-8")
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))


PREV_IDS = ("sha256:" + "c" * 64, "sha256:" + "d" * 64)
# 今晚的情形：换前那一版是 11/12 以后的新命名构建，.env 是 <仓库>@<镜像 id>
PREV_BY_DIGEST = (f"tkos/world-ontology-runtime@{PREV_IDS[0]}", f"tkos/world-ontology-worker@{PREV_IDS[1]}")


def seal(backup: Path) -> None:
    """照 h2 第 7 步写 SHA256SUMS：目录里每个文件一行 <摘要>  ./<名>。"""
    (backup / "SHA256SUMS").write_text("".join(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  ./{p.name}\n"
                                               for p in sorted(backup.iterdir()) if p.name != "SHA256SUMS"),
                                       encoding="utf-8")


def swap_host(tmp_path: Path, current_deploy: dict[str, str], preflight_ok: bool = False, *,
              prev: tuple[str, str] = (PREV_RUNTIME, PREV_WORKER), prev_mcp: str | None = None,
              images_extra: dict | None = None) -> tuple[Path, Path, dict]:
    """套件目录、固定目录和假 docker 的环境：线上跑 20261111.2，换到 20261112.1；部署文件现行的是 current_deploy。
    prev 是线上 .env 与容器上的两个引用：默认旧名标签；PREV_BY_DIGEST 是 11/12–11/16 换上的 <仓库>@<镜像 id>。
    prev_mcp 给了，换前那一版的清单有 images.mcp、.env 有 WORLD_MCP_IMAGE 这一行、world-mcp 跑它；没给就是 20261116.2
    及以前的样子：没有这一行，world-mcp 跑 API 那一行。新版的清单都有 images.mcp。
    预检默认不通过（停在第 3 步）；通过的话，下一步的 docker stop 假 docker 不认（停在第 5 步）。"""
    host, app, release = tmp_path / "host", tmp_path / "app", "20261112.1"
    (host / "deploy").mkdir(parents=True)
    for name in ("lib.sh", "h6-swap.sh", "image_refs.py", "reads.py", "auth_probe.py", "ops_reader.py",
                 "fingerprint-tables.sql", "snapshot-rows.sql", "credentials-rows.sql", "scope-fingerprint.sql"):
        shutil.copy2(KIT / name, host / name)
    (app / "secrets").mkdir(parents=True)
    for name, text in NEW_DEPLOY.items():
        (host / "deploy" / name).write_text(text, encoding="utf-8")
    for name, text in current_deploy.items():
        (app / name).write_text(text, encoding="utf-8")
        (app / name).chmod(0o644)
    for name in ("object-store-access-key", "object-store-secret-key"):
        (app / "secrets" / name).write_text("synthetic", encoding="utf-8")
    live_env = OLD_ENV.replace(PREV_RUNTIME, prev[0]).replace(PREV_WORKER, prev[1])
    if prev_mcp is not None:
        live_env = live_env.replace(f"RUNTIME_WORKER_IMAGE={prev[1]}\n",
                                    f"RUNTIME_WORKER_IMAGE={prev[1]}\nWORLD_MCP_IMAGE={prev_mcp}\n")
    (app / ".env").write_text(live_env, encoding="utf-8")
    (app / ".env").chmod(0o600)
    prev_build, build = app / "releases" / "world-02-20261111.2" / "build", app / "releases" / release / "build"
    prev_build.mkdir(parents=True)
    build.mkdir(parents=True)
    if prev == (PREV_RUNTIME, PREV_WORKER):
        legacy_manifest(prev_build / "build-manifest.json")
    else:
        new_manifest(prev_build / "build-manifest.json", "20261111.2", version="0.11.1", ids=PREV_IDS,
                     mcp=prev_mcp is not None)
    manifest = json.loads(new_manifest(build / "build-manifest.json", release, mcp=True).read_text(encoding="utf-8"))
    (build / "build-manifest.json").write_text(json.dumps({**manifest, "commit": SWAP_COMMIT}), encoding="utf-8")
    (build / f"world-ontology-{release}-amd64-images.tar.gz").write_bytes(gzip.compress(b"images"))
    tar_gz(build / f"world-ontology-{release}-src.tar.gz", {
        "src/memory_service_app/migrations/0001_x.sql": "SELECT 1;\n",
        "deploy/offline-release/compose.external.yaml": NEW_DEPLOY["compose.yaml"],
        "deploy/offline-release/db_admin.py": NEW_DEPLOY["db_admin.py"],
        "deploy/offline-release/db_backup.sh": NEW_DEPLOY["db_backup.sh"]})
    (build / "SHA256SUMS").write_text("".join(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}\n"
                                              for p in sorted(build.iterdir())), encoding="utf-8")
    backup = app / "backups" / "20261112T0900"
    backup.mkdir(parents=True)
    for name, text in (("tkos_example-20261112T090000Z.dump.enc", "synthetic"), ("manifest.json", "{}"),
                       ("schema-migrations.tsv", "0001_x.sql\n")):
        (backup / name).write_text(text, encoding="utf-8")
    seal(backup)
    an_hour_ago = time.time() - 3600
    os.utime(host / "h6-swap.sh", (an_hour_ago, an_hour_ago))  # h6 要一份比它新的备份
    values = {"MODE": "swap", "APP": app, "PROJECT": "tkos-prod-world-ontology", "RELEASE": release,
              "COMMIT": SWAP_COMMIT, "ROWS_BEFORE": 1, "HEAD_BEFORE": "0001_x.sql", "ROWS_AFTER": 1,
              "HEAD_AFTER": "0001_x.sql", "TABLES_AFTER": 1, "FORCED_AFTER": 1, "OPENAPI_VERSION": "0.10.0",
              "PREV_RELEASE": "20261111.2", "PREV_BUILD": prev_build, "BUILD": build, "SRC": build.parent / "src"}
    (host / "kit.env").write_text("".join(f"{k}={v}\n" for k, v in values.items()), encoding="utf-8")
    images = {prev[0]: PREV_IDS[0], prev[1]: PREV_IDS[1], **({prev_mcp: PREV_IDS[0]} if prev_mcp else {})}
    for role, image_id, shown in (("runtime", RUNTIME_ID, SHOWN_RUNTIME), ("worker", WORKER_ID, SHOWN_WORKER),
                                  ("mcp", RUNTIME_ID, SHOWN_MCP)):
        # docker load 进来的是 <仓库>:<发布号>-amd64；带 digest 的引用不看标签、按 digest 就找得到（本机 docker 29 实测）
        images[f"tkos/world-ontology-{role}:{release}-amd64"] = images[f"tkos/world-ontology-{role}@{image_id}"] = image_id
        images[shown] = image_id
    images |= images_extra or {}
    state = {"app": str(app), "images": images, "migrations": "1 0001_x.sql", "preflight_ok": preflight_ok,
             "containers": {"runtime-api": prev[0], "world-mcp": prev_mcp or prev[0], "runtime-worker": prev[1]}}
    (tmp_path / "state.json").write_text(json.dumps(state), encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "docker").write_text(FAKE_DOCKER_FOR_H6, encoding="utf-8")
    (bin_dir / "docker").chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "FAKE_STATE": str(tmp_path / "state.json")}
    return host, app, env


def stop_at_preflight(host: Path, env: dict) -> tuple[str, str]:
    """跑 h6 到第 3 步的预检（假的不通过），返回输出和回退提示下面那一行命令。"""
    done = subprocess.run(["bash", str(host / "h6-swap.sh")], capture_output=True, text=True, check=False, env=env)
    assert done.returncode == 2, done.stdout + done.stderr
    assert "停下：db-preflight 不通过" in done.stdout and "（阶段 env）" in done.stdout, done.stdout + done.stderr
    lines = done.stdout.splitlines()
    hint = next(i for i, line in enumerate(lines) if line.startswith("回退："))
    assert hint + 1 < len(lines), f"回退提示下面没有能照着跑的命令：{lines[hint]}"
    return done.stdout, lines[hint + 1]


def test_h6_stopped_after_installing_deploy_files_prints_a_rollback_of_env_and_deploy_files(tmp_path):
    host, app, env = swap_host(tmp_path, OLD_DEPLOY)
    output, command = stop_at_preflight(host, env)
    assert "换了： compose.yaml db_admin.py db_backup.sh" in output
    assert (app / ".env").read_text(encoding="utf-8") != OLD_ENV
    assert f"RUNTIME_API_IMAGE={SHOWN_RUNTIME}\n" in (app / ".env").read_text(encoding="utf-8")
    assert f"WORLD_MCP_IMAGE={SHOWN_MCP}\n" in (app / ".env").read_text(encoding="utf-8")
    assert "一起拷回" in output and "docker" not in command  # 服务没停，不用重起
    done = subprocess.run(["bash", "-c", command], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    assert (app / ".env").read_text(encoding="utf-8") == OLD_ENV
    assert (app / ".env").stat().st_mode & 0o777 == 0o600
    assert {name: (app / name).read_text(encoding="utf-8") for name in OLD_DEPLOY} == OLD_DEPLOY


def test_h6_takes_the_newest_h2_backup_even_when_a_daily_dump_is_newer(tmp_path):
    """每日备份写进 backups/daily/（遗忘第一期）：它比 h2 那趟新，h6 跳过 daily/、照样认 h2 那趟，走到预检。"""
    host, app, env = swap_host(tmp_path, OLD_DEPLOY)
    daily = app / "backups" / "daily"
    daily.mkdir()
    (daily / "tkos_example-20261128T010000Z.dump.enc").write_text("synthetic", encoding="utf-8")
    output, _ = stop_at_preflight(host, env)
    assert "最新备份：20261112T0900" in output


def refused_for_backup(host: Path, env: dict) -> str:
    done = subprocess.run(["bash", str(host / "h6-swap.sh")], capture_output=True, text=True, check=False, env=env)
    assert done.returncode == 2 and "停下：" in done.stdout and "db-preflight" not in done.stdout, done.stdout + done.stderr
    return done.stdout


@pytest.mark.parametrize("left", [[], ["fingerprint-before.json", "tkos_example-20261128T010000Z.dump.enc"]],
                         ids=["stopped-early", "inconsistent"])
def test_h6_refuses_when_the_newest_h2_run_did_not_finish(tmp_path, left):
    """最新的那趟 h2 停下或 INCONSISTENT（没写 manifest.json）：h6 不退回去用更早的那份。"""
    host, app, env = swap_host(tmp_path, OLD_DEPLOY)
    later = app / "backups" / "world-ontology-20261128T010000Z"
    later.mkdir()
    for name in left:
        (later / name).write_text("synthetic", encoding="utf-8")
    future = time.time() + 5
    os.utime(later, (future, future))
    assert "没有比本脚本新的完整备份" in refused_for_backup(host, env)


def test_h6_refuses_an_old_h2_backup_whose_dump_the_retention_deleted(tmp_path):
    """40 天前的 h2 目录，导出被 prune --apply 删了：删文件会刷新目录的修改时间，h6 不能因此当它是新备份。"""
    host, app, env = swap_host(tmp_path, OLD_DEPLOY)
    backup = app / "backups" / "20261112T0900"
    (backup / "tkos_example-20261001T000000Z.dump.enc").write_text("synthetic", encoding="utf-8")
    seal(backup)
    (app / "backup-keys").mkdir()
    old = time.time() - 40 * 86400
    for path in [*backup.iterdir(), backup]:
        os.utime(path, (old, old))
    pruned = subprocess.run(["/bin/sh", str(ROOT / "deploy" / "offline-release" / "db_backup.sh"), "prune", "--apply"],
                            capture_output=True, text=True, check=False,
                            env={**env, "BACKUP_DIR": str(app / "backups"), "BACKUP_KEY_DIR": str(app / "backup-keys")})
    assert pruned.returncode == 0 and not (backup / "tkos_example-20261001T000000Z.dump.enc").exists(), pruned.stdout
    refused_for_backup(host, env)


def test_h6_refuses_a_fresh_h2_backup_whose_dump_is_gone(tmp_path):
    host, app, env = swap_host(tmp_path, OLD_DEPLOY)
    (app / "backups" / "20261112T0900" / "tkos_example-20261112T090000Z.dump.enc").unlink()
    refused_for_backup(host, env)


# h2 第 0–7 步用到的 docker 子命令。h2 是新套件，却经 compose 跑固定目录里现行的部署文件：$DEPLOYED=old 是加密之前的
# db_backup.sh（11/28 以前，dump 只写明文 .dump，输出没有 key、plain_sha256），new 是本仓库的 db_backup.sh（垫片当 PG 客户端）。
FAKE_DOCKER_FOR_H2 = """#!/usr/bin/env python3
import hashlib, json, os, subprocess, sys
args = sys.argv[1:]
if args[:1] == ["ps"]:
    sys.exit(0)                                   # 没有 runtime-api 容器：不导日志；manifest 的容器清单为空
if args[:1] != ["compose"]:
    sys.exit(9)
service = next(a for a in args if a in ("db-backup", "db-fingerprint"))
sub = args[args.index(service) + 1:]
tables = "gov_x\\t1\\tabc\\n"
if service == "db-fingerprint":
    print(json.dumps({"ok": True, "tables": 1, "sha256": hashlib.sha256(tables.encode()).hexdigest(), "excluded": []}))
elif sub[:1] == ["check"]:
    print('{"ok":true,"operation":"check"}')
elif sub[:1] == ["psql"]:
    sql = sub[sub.index("-c") + 1] if "-c" in sub else sys.stdin.read()
    if "count(*), max(name)" in sql:
        print("1 0001_x.sql")
    elif "gexec" in sql:
        sys.stdout.write(tables)
    elif "gov_tables" in sql:
        print("gov_tables\\t1\\ngov_tables_rls_enabled_and_forced\\t1\\npolicies_public\\t1")
    elif "name, sha256 FROM schema_migrations" in sql:
        print("0001_x.sql\\tabc")
    elif "version()" in sql:
        print("PostgreSQL 17\\t100\\tUTC\\tUTF8\\tC.UTF-8\\t0.8.0")
elif sub[:1] == ["dump"] and os.environ["DEPLOYED"] == "old":
    target = os.path.join(os.environ["APP"], "backups", sub[1])
    name = "tkos_example-20261128T000000Z.dump"
    with open(os.path.join(target, name), "wb") as f:
        f.write(b"plain dump")
    with open(os.path.join(target, name + ".toc"), "w") as f:
        f.write("; toc\\n")
    digest = hashlib.sha256(b"plain dump").hexdigest()
    with open(os.path.join(target, name + ".sha256"), "w") as f:
        f.write(f"{digest}  {name}\\n")
    print(json.dumps({"ok": True, "operation": "dump", "dump": name, "bytes": 10, "sha256": digest}))
elif sub[:1] == ["dump"]:
    app = os.environ["APP"]
    sys.exit(subprocess.run(["/bin/sh", os.environ["DB_BACKUP_SH"], *sub], env={
        **os.environ, "PATH": os.environ["SHIMS"] + ":/usr/bin:/bin:/usr/sbin:/sbin",
        "BACKUP_DIR": app + "/backups", "BACKUP_KEY_DIR": app + "/backup-keys",
        "POSTGRES_EXPECTED_HOST": "db.example", "POSTGRES_EXPECTED_PORT": "5432", "POSTGRES_EXPECTED_DB": "tkos_example",
        "POSTGRES_EXPECTED_ROLE_BACKUP": "tkos_example_backup",
        "POSTGRES_BACKUP_URL": "postgresql://tkos_example_backup:Synthetic123@db.example:5432/tkos_example"}).returncode)
else:
    sys.exit(9)
"""
PG_SHIMS = {"pg_dump": '#!/bin/sh\nfor a in "$@"; do case $a in --file=*) printf "plain dump" > "${a#--file=}" ;; esac; done\n',
            "pg_restore": '#!/bin/sh\necho "; toc"\n', "psql": "#!/bin/sh\ncat > /dev/null\necho ok\n"}


@pytest.mark.skipif(shutil.which("openssl") is None or shutil.which("sha256sum") is None, reason="需要 openssl 与 sha256sum")
@pytest.mark.parametrize("deployed", ["old", "new"])
def test_h2_then_h6_with_the_db_backup_sh_deployed_before_or_after_encryption(tmp_path, deployed):
    """换版前一刻固定目录里还是旧部署文件（新的到 h6 才装）：h2 照样写完 manifest，记下这份导出加没加密，h6 认它、走到预检。"""
    host, app, env = swap_host(tmp_path, OLD_DEPLOY)
    shutil.copy2(KIT / "h2-backup.sh", host / "h2-backup.sh")
    half_an_hour_ago = time.time() - 1800
    os.utime(app / "backups" / "20261112T0900", (half_an_hour_ago, half_an_hour_ago))
    bin_dir, shims = tmp_path / "h2-bin", tmp_path / "h2-shims"
    for folder, files in ((bin_dir, {"docker": FAKE_DOCKER_FOR_H2}), (shims, PG_SHIMS)):
        folder.mkdir()
        for name, text in files.items():
            (folder / name).write_text(text, encoding="utf-8")
            (folder / name).chmod(0o755)
    h2_env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "APP": str(app), "DEPLOYED": deployed,
              "SHIMS": str(shims), "DB_BACKUP_SH": str(ROOT / "deploy" / "offline-release" / "db_backup.sh")}
    done = subprocess.run(["bash", str(host / "h2-backup.sh")], capture_output=True, text=True, check=False, env=h2_env)
    assert done.returncode == 0, done.stdout + done.stderr
    backup = Path(done.stdout.strip().splitlines()[-1].removeprefix("BACKUP_DONE "))
    database = json.loads((backup / "manifest.json").read_text(encoding="utf-8"))["database"]
    plain_sha256 = hashlib.sha256(b"plain dump").hexdigest()
    if deployed == "old":
        assert database["dump"].endswith(".dump") and database["encrypted"] is False and database["key"] is None
    else:
        assert database["dump"].endswith(".dump.enc") and database["encrypted"] is True
        assert (app / database["key"]).is_file()
    assert database["plain_sha256"] == plain_sha256
    output, _ = stop_at_preflight(host, env)
    assert f"最新备份：{backup.name}" in output


def leave_a_stale_snapshot(app: Path) -> None:
    """上一趟 h6 留下的留底；这一趟部署文件和套件相同、没留底，回退不该去拷它。"""
    stale = app / "releases" / "world-02-20261111.2" / "deployed"
    stale.mkdir()
    for name in OLD_DEPLOY:
        (stale / name).write_text("上一趟\n", encoding="utf-8")


def test_h6_rollback_hint_leaves_deploy_files_alone_when_this_run_did_not_replace_them(tmp_path):
    host, app, env = swap_host(tmp_path, NEW_DEPLOY)
    leave_a_stale_snapshot(app)
    output, command = stop_at_preflight(host, env)
    assert "部署文件和套件的相同，不换" in output and "部署文件没换，拷回 .env" in output
    assert "deployed" not in command
    done = subprocess.run(["bash", "-c", command], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    assert (app / ".env").read_text(encoding="utf-8") == OLD_ENV
    assert {name: (app / name).read_text(encoding="utf-8") for name in NEW_DEPLOY} == NEW_DEPLOY


@pytest.mark.parametrize("replaced", [True, False], ids=["deploy-files-replaced", "unchanged-with-stale-snapshot"])
def test_h6_stopped_after_stopping_the_services_restores_this_runs_changes_and_restarts_the_three(tmp_path, replaced):
    host, app, env = swap_host(tmp_path, OLD_DEPLOY if replaced else NEW_DEPLOY, preflight_ok=True)
    if not replaced:
        leave_a_stale_snapshot(app)
    done = subprocess.run(["bash", str(host / "h6-swap.sh")], capture_output=True, text=True, check=False, env=env)
    assert done.returncode == 9 and "（阶段 stopped）" in done.stdout, done.stdout + done.stderr
    lines = done.stdout.splitlines()
    command = lines[lines.index("回退（库不回退；迁移已提交也适用）：") + 1]
    files, start = command.split(" && (cd ", 1)
    assert "up -d --no-deps --no-build --pull never --wait runtime-api runtime-worker" in start and "world-mcp" in start
    restored = subprocess.run(["bash", "-c", files], capture_output=True, text=True, check=False)
    assert restored.returncode == 0, restored.stderr
    assert (app / ".env").read_text(encoding="utf-8") == OLD_ENV
    before = OLD_DEPLOY if replaced else NEW_DEPLOY
    assert {name: (app / name).read_text(encoding="utf-8") for name in before} == before


# ---- h1 开头的服务版本预检（A18，11/12 本人定：服务每次换版都要换版本号） ----------------------------------------
# 新包的版本取上传构建的清单（version），线上的取本机 API 端口上 /openapi.json 的 info.version。
# 读不到或两者相同，h1 打印「停下：…」、退出码 2，后面几节（从第 0 节容器起）都不核、也不碰 docker。

FAKE_CURL = """#!/bin/sh
# 最后一个参数是地址：/openapi.json 回 $LIVE_OPENAPI（空就当连不上），/v1/health 回 200，别的连不上
for a in "$@"; do url=$a; done
case "$url" in
  */openapi.json) [ -n "$LIVE_OPENAPI" ] || exit 7; printf '%s' "$LIVE_OPENAPI" ;;
  */v1/health) echo '{"status":"ok"}' ;;
  *) exit 7 ;;
esac
"""
FAKE_DOCKER_FOR_H1 = """#!/bin/sh
# 只记下被调用过，一律失败：预检停下时不该走到这里
echo "$*" >> "$DOCKER_CALLS"
exit 1
"""


def run_h1(tmp_path: Path, new_version: str | None, live_openapi: str, openapi_version: str = "0.11.1"):
    host = kit(tmp_path)
    for name in ("h1-readonly.sh", "auth_probe.py", "ops_reader.py", "scope-fingerprint.sql"):
        shutil.copy2(KIT / name, host / name)
    text = (host / "kit.env").read_text(encoding="utf-8").replace("OPENAPI_VERSION=0.10.0", f"OPENAPI_VERSION={openapi_version}")
    (host / "kit.env").write_text(text, encoding="utf-8")
    manifest_path = tmp_path / "app" / "releases" / "20261112.1" / "build" / "build-manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if new_version is None:
        manifest.pop("version", None)
    else:
        manifest["version"] = new_version
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, script in (("curl", FAKE_CURL), ("docker", FAKE_DOCKER_FOR_H1)):
        (bin_dir / name).write_text(script, encoding="utf-8")
        (bin_dir / name).chmod(0o755)
    calls = tmp_path / "docker-calls"
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "LIVE_OPENAPI": live_openapi,
           "DOCKER_CALLS": str(calls)}
    done = subprocess.run(["bash", str(host / "h1-readonly.sh")], capture_output=True, text=True, check=False, env=env)
    return done, (calls.read_text(encoding="utf-8") if calls.exists() else "")


def openapi(version) -> str:
    return json.dumps({"openapi": "3.1.0", "info": {"title": "TKOS Memory Service", "version": version}})


def test_h1_stops_when_the_new_package_has_the_live_service_version(tmp_path):
    done, docker = run_h1(tmp_path, "0.11.0", openapi("0.11.0"), openapi_version="0.11.0")
    assert done.returncode == 2, done.stdout + done.stderr
    last = done.stdout.splitlines()[-1]
    assert last.startswith("停下：新包的服务版本 0.11.0 和线上正在跑的相同") and "A18" in last
    assert "服务版本：线上 0.11.0，新包 0.11.0" in done.stdout
    assert "## 0 容器" not in done.stdout and "READONLY" not in done.stdout and docker == ""


@pytest.mark.parametrize(("new_version", "live", "reason"), [
    ("0.11.1", "", "读不到线上正在跑的服务版本"),                       # API 连不上
    ("0.11.1", "not json", "读不到线上正在跑的服务版本"),
    ("0.11.1", json.dumps({"info": {}}), "读不到线上正在跑的服务版本"),
    ("0.11.1", openapi(11), "读不到线上正在跑的服务版本"),
    (None, openapi("0.11.0"), "读不到新包的服务版本"),                  # 清单里没有 version
])
def test_h1_stops_when_either_version_cannot_be_read(tmp_path, new_version, live, reason):
    done, docker = run_h1(tmp_path, new_version, live)
    assert done.returncode == 2, done.stdout + done.stderr
    assert done.stdout.splitlines()[-1].startswith(f"停下：{reason}")
    assert "## 0 容器" not in done.stdout and docker == ""


def test_h1_goes_on_when_the_versions_differ(tmp_path):
    done, docker = run_h1(tmp_path, "0.11.1", openapi("0.11.0"))
    # 后面几节在假 docker 下各自不通过，h1 照旧逐条报完、以 READONLY_CHECK_FAILED 结束；这里只看预检放行了
    assert "服务版本：线上 0.11.0，新包 0.11.1" in done.stdout and "## 0 容器" in done.stdout, done.stdout + done.stderr
    assert "停下：" not in done.stdout and "OPENAPI_VERSION" not in done.stdout and docker != ""
    assert done.stdout.splitlines()[-1] == "READONLY_CHECK_FAILED"


def test_h1_flags_a_kit_whose_openapi_version_is_not_the_new_package(tmp_path):
    done, _ = run_h1(tmp_path, "0.11.1", openapi("0.11.0"), openapi_version="0.11.0")
    assert "不对：kit.env 的 OPENAPI_VERSION 是 0.11.0，新包是 0.11.1" in done.stdout, done.stdout
    assert "## 0 容器" in done.stdout and "停下：" not in done.stdout


# ---- h6 第 1、2 步：打 v<版本> 标签、.env 写 <仓库>:v<版本>-amd64@<镜像 id>（11/16 本人定） ---------------------------

def tagged_state(tmp_path: Path) -> dict:
    return json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))


def test_h6_tags_the_loaded_images_and_pins_the_env_from_the_live_digest_reference(tmp_path):
    # 今晚：换前 .env 是 <仓库>@<镜像 id>（换前那一版认这种写法），换后是 <仓库>:v0.12.0-amd64@<镜像 id>
    host, app, env = swap_host(tmp_path, NEW_DEPLOY, prev=PREV_BY_DIGEST)
    before = (app / ".env").read_text(encoding="utf-8")
    output, command = stop_at_preflight(host, env)
    names = [ref.split("@")[0] for ref in (SHOWN_RUNTIME, SHOWN_WORKER, SHOWN_MCP)]
    for name, image_id in zip(names, (RUNTIME_ID, WORKER_ID, RUNTIME_ID)):
        assert f"打上标签：{name} → {image_id[7:19]}" in output
        assert tagged_state(tmp_path)["images"][name] == image_id
    assert tagged_state(tmp_path)["tagged"] == names                      # world-mcp 的名字也按镜像 id 打上
    after = (app / ".env").read_text(encoding="utf-8")
    # 换前没有 WORLD_MCP_IMAGE：两行改写、补上第三行
    assert after == before.replace(PREV_BY_DIGEST[0], SHOWN_RUNTIME).replace(PREV_BY_DIGEST[1], SHOWN_WORKER) + \
        f"WORLD_MCP_IMAGE={SHOWN_MCP}\n"
    assert "RUNTIME_API_IMAGE=tkos/world-ontology-runtime:v0.12.0-amd64@sha256:" in after
    assert ".env 换了三行（WORLD_MCP_IMAGE 是新补的" in output
    done = subprocess.run(["bash", "-c", command], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    assert (app / ".env").read_text(encoding="utf-8") == before          # 回退拷回的是旧格式的那份


def test_h6_moves_a_version_tag_that_points_at_another_build(tmp_path):
    # 同版本号、另一次构建（比如 GitHub Release 离线包）的镜像先占了这个标签：改指这一版，那个镜像不动
    other = "sha256:" + "e" * 64
    name = SHOWN_RUNTIME.split("@")[0]
    host, _, env = swap_host(tmp_path, NEW_DEPLOY, prev=PREV_BY_DIGEST,
                             images_extra={name: other, "tkos/world-ontology-runtime:v0.12.0-amd64-release": other})
    output, _ = stop_at_preflight(host, env)
    assert f"打上标签：{name} → {RUNTIME_ID[7:19]}（原来指向 {other[7:19]}，已改指这一版）" in output
    images = tagged_state(tmp_path)["images"]
    assert images[name] == RUNTIME_ID and images["tkos/world-ontology-runtime:v0.12.0-amd64-release"] == other


def test_h6_skips_a_version_tag_already_on_this_build(tmp_path):
    host, _, env = swap_host(tmp_path, NEW_DEPLOY, prev=PREV_BY_DIGEST,
                             images_extra={SHOWN_WORKER.split("@")[0]: WORKER_ID})
    output, _ = stop_at_preflight(host, env)
    assert f"标签已在：{SHOWN_WORKER.split('@')[0]} → {WORKER_ID[7:19]}" in output
    assert tagged_state(tmp_path)["tagged"] == [SHOWN_RUNTIME.split("@")[0], SHOWN_MCP.split("@")[0]]


def test_h6_next_swap_accepts_the_version_tagged_env_it_left_tonight(tmp_path):
    # 下一次换版：换前 .env 与容器是今晚换上的 <仓库>:v<版本>-amd64@<镜像 id>，换前那版的清单还是 20261116.1 那种
    prev = (f"tkos/world-ontology-runtime:v0.11.1-amd64@{PREV_IDS[0]}", f"tkos/world-ontology-worker:v0.11.1-amd64@{PREV_IDS[1]}")
    host, app, env = swap_host(tmp_path, NEW_DEPLOY, prev=prev)
    before = (app / ".env").read_text(encoding="utf-8")
    output, command = stop_at_preflight(host, env)
    assert "停下：" in output and "跑的不是" not in output and "不是 20261111.2 的" not in output
    after = (app / ".env").read_text(encoding="utf-8")
    assert after == before.replace(prev[0], SHOWN_RUNTIME).replace(prev[1], SHOWN_WORKER) + f"WORLD_MCP_IMAGE={SHOWN_MCP}\n"
    done = subprocess.run(["bash", "-c", command], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    assert (app / ".env").read_text(encoding="utf-8") == before          # 拷回的旧 .env 没有那一行，compose 照旧用 API 的


PREV_TAGGED = (f"tkos/world-ontology-runtime:v0.11.1-amd64@{PREV_IDS[0]}",
               f"tkos/world-ontology-worker:v0.11.1-amd64@{PREV_IDS[1]}")
PREV_MCP = f"tkos/world-ontology-mcp:v0.11.1-amd64@{PREV_IDS[0]}"


def test_h6_rewrites_the_world_mcp_line_the_live_env_already_has(tmp_path):
    # 再下一次换版：换前那一版已经有 world-mcp 的名字，.env 三行都在，原地改写、行数不变
    host, app, env = swap_host(tmp_path, NEW_DEPLOY, prev=PREV_TAGGED, prev_mcp=PREV_MCP)
    before = (app / ".env").read_text(encoding="utf-8")
    output, command = stop_at_preflight(host, env)
    assert "跑的不是" not in output and "不是 20261111.2 的" not in output, output
    after = (app / ".env").read_text(encoding="utf-8")
    assert after == before.replace(PREV_TAGGED[0], SHOWN_RUNTIME).replace(PREV_TAGGED[1], SHOWN_WORKER).replace(
        PREV_MCP, SHOWN_MCP)
    assert ".env 换了三行（" in output and "新补的" not in output
    done = subprocess.run(["bash", "-c", command], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    assert (app / ".env").read_text(encoding="utf-8") == before


def test_h6_stops_before_touching_the_env_when_the_live_env_is_not_the_previous_release(tmp_path):
    # .env 上是另一份镜像（id 不是换前那一版清单里的）：第 0 步就停，什么都没改
    host, app, env = swap_host(tmp_path, NEW_DEPLOY, prev=(f"tkos/world-ontology-runtime@sha256:{'f' * 64}", PREV_BY_DIGEST[1]))
    before = (app / ".env").read_text(encoding="utf-8")
    done = subprocess.run(["bash", str(host / "h6-swap.sh")], capture_output=True, text=True, check=False, env=env)
    assert done.returncode == 2 and "（阶段 guards）" in done.stdout and "回退：什么都没改。" in done.stdout, done.stdout
    assert (app / ".env").read_text(encoding="utf-8") == before


@pytest.mark.parametrize("mcp_container", [PREV_TAGGED[0], f"tkos/world-ontology-mcp:v0.11.1-amd64@sha256:{'f' * 64}"],
                         ids=["runs-the-api-line", "runs-another-image"])
def test_h6_stops_when_world_mcp_does_not_run_what_the_env_names(tmp_path, mcp_container):
    # .env 有 WORLD_MCP_IMAGE，world-mcp 容器却跑着别的（API 那一行、另一份镜像）：第 0 步就停
    host, app, env = swap_host(tmp_path, NEW_DEPLOY, prev=PREV_TAGGED, prev_mcp=PREV_MCP)
    state = tagged_state(tmp_path)
    state["containers"]["world-mcp"] = mcp_container
    (tmp_path / "state.json").write_text(json.dumps(state), encoding="utf-8")
    before = (app / ".env").read_text(encoding="utf-8")
    done = subprocess.run(["bash", str(host / "h6-swap.sh")], capture_output=True, text=True, check=False, env=env)
    assert done.returncode == 2 and f"停下：world-mcp 跑的不是 {PREV_MCP}" in done.stdout, done.stdout
    assert "（阶段 guards）" in done.stdout and (app / ".env").read_text(encoding="utf-8") == before


FAKE_DOCKER_INSPECT = """#!/bin/sh
# docker inspect <容器> --format …：Config.Image 回 $CONFIG_IMAGE，.Image 回 $IMAGE_ID
case "$4" in *Config.Image*) echo "$CONFIG_IMAGE" ;; *) echo "$IMAGE_ID" ;; esac
"""


@pytest.mark.parametrize(("config_image", "image_id", "want", "ok"), [
    (SHOWN_RUNTIME, RUNTIME_ID, SHOWN_RUNTIME, True),                        # docker 29 + compose：原样保留（本机实测）
    (SHOWN_RUNTIME.split("@")[0], RUNTIME_ID, SHOWN_RUNTIME, True),          # 只剩 <仓库>:<标签>，镜像 id 对得上
    (SHOWN_RUNTIME.split("@")[0], WORKER_ID, SHOWN_RUNTIME, False),          # 只剩标签，镜像 id 不是这一版
    (f"tkos/world-ontology-runtime@{RUNTIME_ID}", RUNTIME_ID, SHOWN_RUNTIME, False),
    (PREV_BY_DIGEST[0], PREV_IDS[0], PREV_BY_DIGEST[0], True),               # 换前那一版的写法照旧要逐字相同
    ("tkos/world-ontology-runtime", PREV_IDS[0], PREV_BY_DIGEST[0], False),
    (PREV_RUNTIME, PREV_IDS[0], PREV_RUNTIME, True),
])
def test_image_is_accepts_the_pinned_reference_or_its_tag_with_the_same_image(tmp_path, config_image, image_id, want, ok):
    host = kit(tmp_path)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "docker").write_text(FAKE_DOCKER_INSPECT, encoding="utf-8")
    (bin_dir / "docker").chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "CONFIG_IMAGE": config_image,
           "IMAGE_ID": image_id}
    done = source_lib(host, f'if image_is c1 "{want}"; then echo yes; else echo no; fi', env)
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout == ("yes\n" if ok else "no\n")


# ---- h1 第 0、2 节与 h7 第 1 节：world-mcp 容器跑的是 .env 给它的那一串，docker ps 显示自己的名字 ------------------------
# 假 docker 只答三个常驻容器和镜像的只读查询；compose 一律失败（h1、h7 照旧逐条报完，这里只看容器那几行）。

FAKE_DOCKER_CONTAINERS = """#!/usr/bin/env python3
import json, os, sys
state = json.load(open(os.environ["FAKE_STATE"], encoding="utf-8"))
args = sys.argv[1:]
filters = [args[i + 1] for i, a in enumerate(args) if a == "--filter"]
def label(name):
    return [f.split("=", 2)[2] for f in filters if f.startswith(f"label=com.docker.compose.{name}=")]
containers = state["containers"] if label("project") in ([state["project"]], []) else {}
if args[:1] == ["ps"]:
    ids = [f[3:] for f in filters if f.startswith("id=")]
    for service, c in containers.items():
        if (label("service") and service not in label("service")) or (ids and f"c-{service}" not in ids):
            continue
        print(f"c-{service}" if "-q" in args or "-aq" in args else c["shown"] if ids else f"{service}-1 {c['shown']} Up")
elif args[:1] == ["inspect"]:
    c, fmt = state["containers"][args[1][2:]], args[3]
    print(state["app"] if "working_dir" in fmt else c["config"] if "Config.Image" in fmt else
          "healthy" if "Health" in fmt else c["id"])
elif args[:2] == ["image", "inspect"] and args[2] in state["images"]:
    print(state["images"][args[2]] if "--format" in args else "[]")
else:
    sys.exit(1)
"""
LEGACY_API = "tkos/ontology-runtime:world-02-20261111.2-amd64"
LEGACY_WORKER = "tkos/ontology-worker:world-02-20261111.2-amd64"


def running(config: str, image_id: str, shown: str | None = None) -> dict:
    return {"config": config, "id": image_id, "shown": shown or config.split("@")[0]}


def containers_host(tmp_path: Path, script: str, env_lines: dict[str, str], containers: dict[str, dict],
                    prev_mcp: bool = False) -> subprocess.CompletedProcess:
    """kit() 的套件（新版有 images.mcp）加上 script（h1 或 h7）；.env 写 env_lines，三个容器是 containers。
    prev_mcp=True 时换前那一版是有 world-mcp 名字的新命名构建（v0.11.1），否则是旧名的 20261111.2。"""
    host = kit(tmp_path)
    for name in (script, "auth_probe.py", "ops_reader.py", "scope-fingerprint.sql"):
        shutil.copy2(KIT / name, host / name)
    text = (host / "kit.env").read_text(encoding="utf-8").replace("OPENAPI_VERSION=0.10.0", f"OPENAPI_VERSION={VERSION}")
    (host / "kit.env").write_text(text, encoding="utf-8")
    app = tmp_path / "app"
    if prev_mcp:
        new_manifest(app / "releases" / "world-02-20261111.2" / "build" / "build-manifest.json", "20261111.2",
                     version="0.11.1", ids=PREV_IDS, mcp=True)
    (app / ".env").write_text(f"COMPOSE_PROJECT_NAME=tkos-prod-world-ontology\nRUNTIME_HTTP_PORT=8050\n"
                              + "".join(f"{k}={v}\n" for k, v in env_lines.items()), encoding="utf-8")
    (app / ".env").chmod(0o600)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("docker", FAKE_DOCKER_CONTAINERS), ("curl", FAKE_CURL)):
        (bin_dir / name).write_text(body, encoding="utf-8")
        (bin_dir / name).chmod(0o755)
    state = {"project": "tkos-prod-world-ontology", "app": str(app), "containers": containers,
             "images": {c["config"]: c["id"] for c in containers.values()}}
    (tmp_path / "state.json").write_text(json.dumps(state), encoding="utf-8")
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "FAKE_STATE": str(tmp_path / "state.json"),
           "LIVE_OPENAPI": openapi("0.11.1")}
    return subprocess.run(["bash", str(host / script)], capture_output=True, text=True, check=False, env=env)


@pytest.mark.parametrize(("prev_mcp", "mcp_runs", "good"), [
    # 下一次换版：换前没有 world-mcp 的名字，.env 没有那一行，world-mcp 跑 API 那一行
    (False, LEGACY_API, True),
    (False, f"tkos/world-ontology-mcp:v0.11.1-amd64@{PREV_IDS[0]}", False),
    # 再下一次：.env 有 WORLD_MCP_IMAGE，world-mcp 跑它；跑 API 那一行就不对
    (True, PREV_MCP, True),
    (True, PREV_TAGGED[0], False),
], ids=["old-env-api-line", "old-env-other", "mcp-line", "mcp-line-but-api"])
def test_h1_checks_world_mcp_runs_what_the_env_gives_it(tmp_path, prev_mcp, mcp_runs, good):
    api, worker = (PREV_TAGGED if prev_mcp else (LEGACY_API, LEGACY_WORKER))
    env_lines = {"RUNTIME_API_IMAGE": api, "RUNTIME_WORKER_IMAGE": worker, **({"WORLD_MCP_IMAGE": PREV_MCP} if prev_mcp else {})}
    want = PREV_MCP if prev_mcp else LEGACY_API
    done = containers_host(tmp_path, "h1-readonly.sh", env_lines, {
        "runtime-api": running(api, PREV_IDS[0]), "runtime-worker": running(worker, PREV_IDS[1]),
        "world-mcp": running(mcp_runs, PREV_IDS[0])}, prev_mcp=prev_mcp)
    out = done.stdout
    assert "## 0 容器" in out, out + done.stderr
    assert f"换前那一版（回滚用）：{api}、{worker}、world-mcp {want}" in out, out
    assert f"新版镜像（.env 将这样写）：{SHOWN_RUNTIME}、{SHOWN_WORKER}、{SHOWN_MCP}" in out, out
    assert ("不对：.env 给" not in out) and ("不对：runtime-api" not in out) and ("不对：runtime-worker" not in out), out
    if good:
        assert f"  world-mcp：{want} healthy" in out and "不对：world-mcp" not in out, out
    else:
        assert f"不对：world-mcp 应是 {want} 且 healthy" in out, out


NEW_ENV = {"RUNTIME_API_IMAGE": SHOWN_RUNTIME, "RUNTIME_WORKER_IMAGE": SHOWN_WORKER, "WORLD_MCP_IMAGE": SHOWN_MCP}


def after_swap(mcp: dict) -> dict:
    return {"runtime-api": running(SHOWN_RUNTIME, RUNTIME_ID), "runtime-worker": running(SHOWN_WORKER, WORKER_ID),
            "world-mcp": mcp}


def test_h7_finds_world_mcp_on_its_own_name(tmp_path):
    done = containers_host(tmp_path, "h7-verify.sh", NEW_ENV, after_swap(running(SHOWN_MCP, RUNTIME_ID)))
    out = done.stdout
    assert "== 1 容器" in out, out + done.stderr
    assert f"world-mcp-1 tkos/world-ontology-mcp:v{VERSION}-amd64 Up" in out
    assert "FAIL 容器" not in out and "FAIL .env" not in out and "注意：" not in out, out


def test_h7_fails_a_world_mcp_left_on_the_api_line(tmp_path):
    # .env 丢了 WORLD_MCP_IMAGE：compose 退回 API 那一行，world-mcp 起来了但不是这一版要的名字
    env_lines = {k: v for k, v in NEW_ENV.items() if k != "WORLD_MCP_IMAGE"}
    done = containers_host(tmp_path, "h7-verify.sh", env_lines, after_swap(running(SHOWN_RUNTIME, RUNTIME_ID)))
    out = done.stdout
    assert f"FAIL 容器 world-mcp：{SHOWN_RUNTIME} healthy（应 {SHOWN_MCP} healthy）" in out, out
    assert f"FAIL .env 给 world-mcp 的是 {SHOWN_RUNTIME}，应是 {SHOWN_MCP}" in out, out
    assert "FAIL 容器 runtime-api" not in out and "FAIL 容器 runtime-worker" not in out, out


def test_h7_notes_a_world_mcp_shown_only_by_image_id(tmp_path):
    # 主机上 tkos/world-ontology-mcp 没有指向这个镜像的标签：服务照常，docker ps 只显示镜像 id（本机 docker 29 实测），只提示
    mcp = running(SHOWN_MCP, RUNTIME_ID, shown=RUNTIME_ID[7:19])
    done = containers_host(tmp_path, "h7-verify.sh", NEW_ENV, after_swap(mcp))
    out = done.stdout
    assert f"注意：world-mcp 在 docker ps 上显示 {RUNTIME_ID[7:19]}，不是 tkos/world-ontology-mcp:v{VERSION}-amd64" in out, out
    assert "FAIL 容器 world-mcp" not in out and "FAIL .env" not in out, out


# ---- 生产镜像引用的写法只在 image_refs.py 定：reference_for 拼，reference_problem 核 ------------------------------------

def test_the_one_reference_shape_round_trips():
    for repository, image_id in (("tkos/world-ontology-runtime", RUNTIME_ID), ("tkos/world-ontology-mcp", RUNTIME_ID)):
        value = refs.reference_for(repository, VERSION, image_id)
        assert value == f"{repository}:v{VERSION}-amd64@{image_id}"
        assert refs.reference_problem(value, repository) is None
    arm = refs.reference_for("tkos/world-ontology-worker", "1.2.30", WORKER_ID, "arm64")
    assert arm == f"tkos/world-ontology-worker:v1.2.30-arm64@{WORKER_ID}"
    assert refs.reference_problem(arm, "tkos/world-ontology-worker", "arm64") is None


@pytest.mark.parametrize("value", [
    f"tkos/world-ontology-runtime@{RUNTIME_ID}",                      # 11/12–11/16 的写法：只有镜像 id
    "tkos/world-ontology-runtime:v0.12.0-amd64",                      # 只有标签
    f"tkos/world-ontology-runtime:20261116.1-amd64@{RUNTIME_ID}",     # 发布号标签
    f"tkos/world-ontology-runtime:0.12.0-amd64@{RUNTIME_ID}",         # 少了 v
    f"tkos/world-ontology-runtime:v0.12-amd64@{RUNTIME_ID}",          # 版本不是 x.y.z
    f"tkos/world-ontology-runtime:v0.12.0-arm64@{RUNTIME_ID}",        # 别的架构
    f"tkos/world-ontology-runtime:v0.12.0-amd64@sha256:{'a' * 63}",   # 镜像 id 短一位
    f"tkos/world-ontology-runtime:v0.12.0-amd64@{RUNTIME_ID}\n",      # 尾巴多了东西
    f"tkos/ontology-runtime:v0.12.0-amd64@{RUNTIME_ID}",              # 旧仓库名
    f"tkos/world-ontology-worker:v0.12.0-amd64@{RUNTIME_ID}",         # 别的角色的仓库
    "",
])
def test_anything_else_is_not_a_production_reference(value):
    problem = refs.reference_problem(value, "tkos/world-ontology-runtime")
    assert problem is not None and "tkos/world-ontology-runtime:v<版本>-amd64@sha256:<镜像 id>" in problem
