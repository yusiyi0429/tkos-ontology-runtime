#!/usr/bin/env python3
"""world 本体服务（world-ontology-prod）的镜像构建：按指定提交构建 world-ontology/runtime 与
world-ontology/worker 两个镜像，标签 v<版本>-<架构>，打成可传到主机的包并写 SHA256SUMS。

命名 2026-11-12 起按部署规范改过（本人定）：仓库名带 world-ontology，标签里没有 world-02 也没有提交号。
之前的 world-ontology/ontology-*:world-02-<发布号或短提交>-amd64 只作回滚引用留在主机上，这里不再产出；
check_image_name 守着，新标签里出现 world-02、旧仓库名或这次提交的短 SHA 就拒绝。
2026-11-16 起（本人定：docker ps 要看得出名字和版本号）镜像标签是 v<版本>-<架构>，版本取提交里 pyproject.toml 的
version（x.y.z），不带发布号、不带日期；生产 .env 写 <仓库>:v<版本>-<架构>@sha256:<镜像 id>，内容仍按 digest 锁定，
build-manifest.json 的 images.*.reference 就是这个值；构建后核过本机能按它找到镜像。（11/12–11/16 的构建标签是
<发布号>-<架构>、reference 是 <仓库>@<镜像 id>，换版套件的 image_refs.py 两种都认。）
2026-11-17 起（本人 11/16 定：docker ps 要分得出 runtime-api 和 world-mcp，不重出镜像、不拆镜像）runtime 镜像再打一个
world-ontology/mcp:v<版本>-<架构>，只有 world-mcp 容器用它；清单多一项 images.mcp（id 与 images.runtime 相同），
docker save 带上这个标签。

发布号是「构建日期.当日序号」，例如 20261110.1，由构建人在 --release 给出：用在包名、输出目录、清单的 release 与
顶层 tag，并作为内部构建号写进镜像；不进镜像标签。标签里不放提交号（部署规范禁止镜像标签含 Git 短 SHA），完整提交号
只写进 OCI 标签 org.opencontainers.image.revision 和 build-manifest.json。
同一个发布号只构建一次：输出目录已存在就拒绝。镜像标签不重新指向：本机已有同名的 v<版本>-<架构> 标签就拒绝
（A18 每次换版都换版本号；同版本的 GitHub Release 离线包 prepare_images.py 也打这个标签，先在本机构建过它的话，
确认它已打包、不再要之后先 docker rmi 那个标签）。

源码一律是 git archive 出来的那个提交，不用工作区。第三方 wheel 按提交里 requirements.lock 的哈希取：
--wheel-cache 给的目录里有、架构对得上、哈希在锁里的直接复用，缺的在 Docker 里用 pip 下载（与
deploy/offline-release/prepare_wheelhouse.py 同一个镜像与平台标签）；项目 wheel 从提交源码构建。
镜像按提交里的 Dockerfile 构建（与 prepare_images.py 同样的 target 与 build-arg），不打 vX.Y.Z 的正式版本标签，
不出任何基础镜像：库和对象存储外接，整库导出用的 PG 17 客户端在 API 镜像里（Dockerfile 的 pgclient 段，11/12 起）。

用法：
  python3 deploy/world-02/build_images.py --commit origin/main --release 20261110.1 --arch amd64 \\
      --output-dir ~/tkos-world-02-build [--wheel-cache <已有 wheelhouse 目录>]
产物在 <输出目录>/world-ontology-<发布号>-<架构>/：
  world-ontology-<发布号>-src.tar.gz            提交源码，主机上解到 releases/<发布号>/src
  world-ontology-<发布号>-<架构>-images.tar.gz   两个镜像（runtime 带 mcp 那个名字）的 docker save（gzip）
  build-manifest.json                           发布号、完整提交号、版本、镜像 id、标签与 digest 引用、镜像内 0.2 安装材料的核对
  SHA256SUMS                                    以上三个文件
发布号也作为内部构建号写进两个镜像的 WORLD_BUILD（--build-arg WORLD_BUILD），GET /v1/whoami 报出（A18）。
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import gzip
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[2]
# 仓库名、版本号和生产镜像引用的写法只在换版套件的 image_refs.py 定（主机上核 .env 的就是它），这里取用，不另写一份。
_refs = importlib.util.spec_from_file_location("world_swap_image_refs",
                                               Path(__file__).resolve().parent / "external-swap" / "image_refs.py")
image_refs = importlib.util.module_from_spec(_refs)
_refs.loader.exec_module(image_refs)
REPOSITORIES = {role: repository for role, repository in image_refs.NEW.items() if role not in image_refs.ALIAS_OF}
# 不另构建的名字：角色 → (它就是哪个角色的镜像, 仓库)。world-mcp 跑 runtime 镜像，换个仓库名 docker ps 才分得出来
ALIASES = {role: (of, image_refs.NEW[role]) for role, of in image_refs.ALIAS_OF.items()}
NAMES = {**REPOSITORIES, **{role: repository for role, (_, repository) in ALIASES.items()}}
# 2026-11-11 以前的仓库名：主机上的回滚引用还用着，新构建不许再用
LEGACY_REPOSITORIES = set(image_refs.LEGACY.values())
PACKAGE = "world-ontology"
ARCH_TOKENS = {"amd64": "x86_64", "arm64": "aarch64"}
RELEASE = re.compile(r"(?P<date>[0-9]{8})\.(?P<seq>[1-9][0-9]*)")
VERSION = image_refs.VERSION


def release_tag(release: str, arch: str) -> str:
    """<构建日期.当日序号>-<架构>；日期必须是真实日期，标签里没有提交号。"""
    match = RELEASE.fullmatch(release)
    if not match:
        raise ValueError(f"RELEASE_FORMAT:{release}（应为 YYYYMMDD.N，例如 20261110.1）")
    datetime.strptime(match["date"], "%Y%m%d")
    if arch not in ARCH_TOKENS:
        raise ValueError(f"ARCH:{arch}")
    return f"{release}-{arch}"


def image_tag(version: str, arch: str) -> str:
    """镜像标签 v<版本>-<架构>：版本只能是 x.y.z（换版套件按它写 .env、h1 按它核 A18），不带发布号。"""
    if not VERSION.fullmatch(version):
        raise ValueError(f"VERSION_FORMAT:{version}（应为 x.y.z，取自 pyproject.toml）")
    if arch not in ARCH_TOKENS:
        raise ValueError(f"ARCH:{arch}")
    return image_refs.shown_tag(version, arch)


def read_version(pyproject: str) -> str:
    """pyproject.toml 正文里 [project] 的 version。"""
    match = re.search(r'^version = "([^"]+)"$', pyproject, re.MULTILINE)
    if not match:
        raise ValueError("VERSION_MISSING:pyproject.toml")
    return match.group(1)


def image_entry(repository: str, image_id: str, arch: str, version: str, commit: str) -> dict:
    """build-manifest.json 的 images.<角色>：reference 就是生产 .env 要写的 <仓库>:v<版本>-<架构>@<镜像 id>。
    写进清单前按换版套件核 .env 的同一个函数核一遍：主机上会被拒的引用，在构建这一步就停。"""
    tag = f"{repository}:{image_tag(version, arch)}"
    reference = image_refs.reference_for(repository, version, image_id, arch)
    problem = image_refs.reference_problem(reference, repository, arch)
    if problem:
        raise ValueError(f"REFERENCE_FORMAT:{problem}")
    return {"tag": tag, "id": image_id, "reference": reference, "architecture": arch,
            "version": version, "revision": commit}


def with_aliases(images: dict, arch: str, version: str, commit: str) -> dict:
    """构建出的 images 加上别名各一项：id 就是它所指角色的镜像 id，标签、reference 换成别名的仓库。"""
    return {**images, **{role: image_entry(repository, images[of]["id"], arch, version, commit)
                         for role, (of, repository) in ALIASES.items()}}


def world_build(inspected: dict) -> str | None:
    """docker image inspect 的一项里 WORLD_BUILD 的值（Dockerfile 由 --build-arg WORLD_BUILD 写入）；没有为 None。"""
    for entry in (inspected.get("Config") or {}).get("Env") or []:
        key, _, value = entry.partition("=")
        if key == "WORLD_BUILD":
            return value
    return None


def package_names(release: str, arch: str) -> dict[str, str]:
    """输出目录与两个包的文件名：world-ontology-<发布号>-<架构>/、…-src.tar.gz、…-<架构>-images.tar.gz。"""
    tag = release_tag(release, arch)
    return {"directory": f"{PACKAGE}-{tag}", "source": f"{PACKAGE}-{release}-src.tar.gz",
            "images": f"{PACKAGE}-{tag}-images.tar.gz"}


def check_image_name(image: str, version: str, arch: str, commit: str) -> None:
    """新命名的守门：仓库只能是 world-ontology/*，标签只能是 v<版本>-<架构>；
    出现 world-02、旧仓库名或这次提交的短 SHA 都拒绝（防止改回旧写法）。"""
    repository, _, tag = image.rpartition(":")
    problems = []
    if repository in LEGACY_REPOSITORIES:
        problems.append(f"LEGACY_REPOSITORY:{repository}")
    elif repository not in NAMES.values():
        problems.append(f"REPOSITORY:{repository}")
    if "world-02" in image:
        problems.append("WORLD_02_IN_NAME")
    if re.fullmatch(r"[0-9a-f]{40}", commit) is None:
        problems.append("COMMIT_NOT_FULL")
    elif commit[:7] in tag:
        problems.append(f"SHORT_SHA_IN_TAG:{commit[:7]}")
    if tag != image_tag(version, arch):
        problems.append(f"TAG:{tag}")
    if problems:
        raise ValueError(f"IMAGE_NAME:{image}:{','.join(problems)}")
# 镜像里必须带上、且与提交源码逐字节一致的 0.2 安装材料（install-profile、set-registry 要读）。
WORLD_02_DOCS = {
    "/opt/world-ontology/docs/contracts/world-profile-0.2.json": "docs/contracts/world-profile-0.2.json",
    "/opt/world-ontology/docs/contracts/tkos-world-0.2.md": "docs/contracts/tkos-world-0.2.md",
    "/opt/world-ontology/docs/contracts/world-registry-0.2.json": "docs/contracts/world-registry-0.2.json",
    "/opt/world-ontology/docs/runtime-world-support-0.2.json": "docs/runtime-world-support-0.2.json",
}
DEPLOY_SCRIPTS = "deploy/world-02/provision-and-install.sh"
PROBE = """
import hashlib, json, sys
from memory_service_runtime.governed.protocol import SUPPORTED_PROTOCOL_CONTRACTS
print(json.dumps({"docs": {p: hashlib.sha256(open(p, "rb").read()).hexdigest() for p in sys.argv[1:]},
                  "world_0_2_supported": ("tkos.world", "tkos.world/0.2") in SUPPORTED_PROTOCOL_CONTRACTS}))
"""


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def run(argv: list[str], **kwargs) -> str:
    result = subprocess.run(argv, text=True, capture_output=True, check=False, **kwargs)
    if result.returncode:
        sys.stderr.write(result.stderr[-4000:])
        raise RuntimeError(f"COMMAND_FAILED:{' '.join(argv[:3])}:{result.returncode}")
    return result.stdout.strip()


def gzip_into(stream, target: Path) -> None:
    with target.open("wb") as raw, gzip.GzipFile(filename="", fileobj=raw, mode="wb", compresslevel=6, mtime=0) as out:
        shutil.copyfileobj(stream, out, length=1024 * 1024)


# 同 prepare_wheelhouse.py：Linux 上的 CPython 一定装与一定不装的环境标记，别的拒绝。
LINUX_CPYTHON_MARKERS = {
    None, "implementation_name != 'pypy'", "platform_python_implementation != 'PyPy'",
    "sys_platform != 'emscripten'", "implementation_name != 'PyPy' and platform_python_implementation != 'PyPy'",
}
SKIPPED_MARKERS = {"sys_platform == 'win32'", "sys_platform == 'emscripten'"}


def lock_specs(lock_text: str) -> list[str]:
    """requirements.lock 里 Linux 要装的 name==version（同 prepare_wheelhouse.py 的解析）。"""
    specs = []
    for line in lock_text.splitlines():
        match = re.match(r"^([A-Za-z0-9_.-]+==[^ ;\\]+)(?:\s*;\s*(.+?))?\s*\\?$", line)
        if not match or match.group(2) in SKIPPED_MARKERS:
            continue
        if match.group(2) not in LINUX_CPYTHON_MARKERS:
            raise RuntimeError(f"UNSUPPORTED_REQUIREMENT_MARKER:{match.group(2)}")
        specs.append(match.group(1))
    return specs


def project_name(text: str) -> str:
    return re.split(r"-\d|==", text, maxsplit=1)[0].lower().replace("_", "-")


def wheel_fits(name: str, arch: str) -> bool:
    platform = name[:-len(".whl")].split("-")[-1]
    return platform == "any" or ARCH_TOKENS[arch] in platform


def wheelhouse(source: Path, arch: str, cache: Path | None, out: Path) -> None:
    """第三方 wheel（先复用缓存，缺的下载）加提交源码构建的项目 wheel；每个第三方 wheel 的哈希都在锁里。"""
    lock = (source / "requirements.lock").read_text(encoding="utf-8")
    specs = lock_specs(lock)
    wanted = {project_name(spec): spec for spec in specs}
    for wheel in sorted(cache.glob("*.whl")) if cache else []:
        if (project_name(wheel.name) in wanted and wheel_fits(wheel.name, arch)
                and f"sha256:{sha256(wheel)}" in lock and not (out / wheel.name).exists()):
            shutil.copy2(wheel, out / wheel.name)
    have = {project_name(wheel.name) for wheel in out.glob("*.whl")}
    missing = [spec for name, spec in wanted.items() if name not in have]
    if missing:
        sys.path.insert(0, str(source / "deploy/offline-release"))
        import prepare_wheelhouse  # 提交里的发布工具：下载用的镜像与平台标签以它为准
        command = ["docker", "run", "--rm", "--volume", f"{out.resolve()}:/output", prepare_wheelhouse.DOWNLOADER_IMAGE,
                   "python", "-m", "pip", "download", "--no-deps", "--only-binary=:all:", "--implementation", "cp",
                   "--python-version", "312", "--dest", "/output"]
        for platform in prepare_wheelhouse.PLATFORMS[arch]:
            command += ["--platform", platform]
        print(f"downloading {len(missing)} wheels for {arch} ...", flush=True)
        run(command + missing)
    wheels = sorted(out.glob("*.whl"))
    if {project_name(w.name) for w in wheels} != set(wanted) or len(wheels) != len(wanted):
        raise RuntimeError("WHEELHOUSE_INCOMPLETE")
    for wheel in wheels:
        if not wheel_fits(wheel.name, arch) or f"sha256:{sha256(wheel)}" not in lock:
            raise RuntimeError(f"WHEEL_NOT_IN_LOCK:{wheel.name}")
    run(["uv", "build", "--wheel", "--out-dir", str(out), str(source)])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--commit", required=True, help="要构建的提交（分支名、标签或提交号）")
    parser.add_argument("--release", required=True, help="发布号：构建日期.当日序号，例如 20261110.1")
    parser.add_argument("--arch", choices=sorted(ARCH_TOKENS), default="amd64")
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--wheel-cache", type=Path, help="已有的 wheelhouse 目录，架构与哈希对得上的第三方 wheel 直接复用")
    args = parser.parse_args()

    commit = run(["git", "-C", str(ROOT), "rev-parse", "--verify", f"{args.commit}^{{commit}}"])
    tag = release_tag(args.release, args.arch)
    names = package_names(args.release, args.arch)
    out = args.output_dir.expanduser().resolve() / names["directory"]
    if out.exists():
        raise RuntimeError(f"OUTPUT_ALREADY_EXISTS:{out}")
    # 镜像标签按这个提交的版本号：构建前先从提交里读，好在动手之前就核名字、查重
    version = read_version(run(["git", "-C", str(ROOT), "show", f"{commit}:pyproject.toml"]))
    for repository in NAMES.values():
        image = f"{repository}:{image_tag(version, args.arch)}"
        check_image_name(image, version, args.arch, commit)
        # 标签不重新指向：本机已有同名标签（同版本的上一次内部构建，或同版本的离线包镜像）就拒绝
        if subprocess.run(["docker", "image", "inspect", image], capture_output=True).returncode == 0:
            raise RuntimeError(f"TAG_ALREADY_EXISTS:{image}（换版本号；或确认那份镜像已打包、不再要之后先 docker rmi 这个标签）")
    src_package = out / names["source"]
    images_package = out / names["images"]

    with tempfile.TemporaryDirectory(prefix="world-02-build-") as temporary:
        work = Path(temporary)
        archive = work / "source.tar"
        run(["git", "-C", str(ROOT), "archive", "--format=tar", f"--output={archive}", commit])
        source = work / "source"
        source.mkdir()
        with tarfile.open(archive) as tar:
            tar.extractall(source, filter="data")
        if read_version((source / "pyproject.toml").read_text(encoding="utf-8")) != version:
            raise RuntimeError("VERSION_CHANGED_IN_ARCHIVE")
        wheels = work / "wheels"
        wheels.mkdir()
        wheelhouse(source, args.arch, args.wheel_cache.expanduser() if args.wheel_cache else None, wheels)

        build_date = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        images = {}
        for target, repository in REPOSITORIES.items():
            image = f"{repository}:{image_tag(version, args.arch)}"
            print(f"building {image} ...", flush=True)
            run(["docker", "buildx", "build", "--load", "--platform", f"linux/{args.arch}",
                 "--build-context", f"wheelhouse={wheels}", "--target", target,
                 "--build-arg", f"VERSION={version}", "--build-arg", f"VCS_REF={commit}",
                 "--build-arg", f"BUILD_DATE={build_date}", "--build-arg", f"WORLD_BUILD={args.release}",
                 "--tag", image, str(source)])
            item = json.loads(run(["docker", "image", "inspect", image]))[0]
            labels = item["Config"].get("Labels") or {}
            if (item["Os"], item["Architecture"]) != ("linux", args.arch) or labels.get(
                    "org.opencontainers.image.revision") != commit or labels.get("org.opencontainers.image.version") != version:
                raise RuntimeError(f"IMAGE_MISMATCH:{image}")
            # whoami 报的内部构建号（A18）就是这个发布号：镜像里没写对就不出包
            if world_build(item) != args.release:
                raise RuntimeError(f"WORLD_BUILD_MISMATCH:{image}:{world_build(item)}")
            # 生产 .env 写的就是这个引用（<仓库>:v<版本>-<架构>@<镜像 id>）。containerd 镜像库里镜像 id 即 digest，
            # docker load 之后也按它找得到（11/12、11/16 本机实测）；本机若是旧的 graphdriver 镜像库，这里就找不到，
            # 停下而不是产出主机起不来的引用。
            images[target] = image_entry(repository, item["Id"], item["Architecture"], version, commit)
            reference = images[target]["reference"]
            found = subprocess.run(["docker", "image", "inspect", reference, "--format", "{{.Id}}"],
                                   capture_output=True, text=True)
            if found.returncode or found.stdout.strip() != item["Id"]:
                raise RuntimeError(f"DIGEST_REFERENCE_UNRESOLVED:{reference}")
        images = with_aliases(images, args.arch, version, commit)
        for role, (of, _) in ALIASES.items():
            run(["docker", "tag", images[of]["tag"], images[role]["tag"]])
            for name in (images[role]["tag"], images[role]["reference"]):
                found = subprocess.run(["docker", "image", "inspect", name, "--format", "{{.Id}}"],
                                       capture_output=True, text=True)
                if found.returncode or found.stdout.strip() != images[of]["id"]:
                    raise RuntimeError(f"ALIAS_UNRESOLVED:{name}")

        probe = json.loads(run(["docker", "run", "--rm", "--platform", f"linux/{args.arch}", "--network", "none",
                                "--entrypoint", "python", images["runtime"]["tag"], "-c", PROBE, *WORLD_02_DOCS]))
        expected = {inside: sha256(source / relative) for inside, relative in WORLD_02_DOCS.items()}
        if probe["docs"] != expected or probe["world_0_2_supported"] is not True:
            raise RuntimeError("WORLD_0_2_DOCS_MISMATCH")
        deploy_scripts = (source / DEPLOY_SCRIPTS).is_file()

        out.mkdir(parents=True)
        with archive.open("rb") as stream:
            gzip_into(stream, src_package)
        saver = subprocess.Popen(["docker", "save", *(entry["tag"] for entry in images.values())],
                                 stdout=subprocess.PIPE)
        gzip_into(saver.stdout, images_package)
        if saver.wait():
            raise RuntimeError("DOCKER_SAVE_FAILED")

    manifest = {"schema_version": "tkos.world-ontology-build/3", "release": args.release, "commit": commit, "tag": tag,
                "architecture": args.arch,
                "version": version, "build_date": build_date, "images": images,
                "world_0_2_docs_sha256": expected, "world_0_2_supported": True,
                "deploy_scripts_included": deploy_scripts,
                "files": {path.name: {"bytes": path.stat().st_size, "sha256": sha256(path)}
                          for path in (src_package, images_package)}}
    (out / "build-manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out / "SHA256SUMS").write_text("".join(
        f"{sha256(path)}  {path.name}\n" for path in (src_package, images_package, out / "build-manifest.json")),
        encoding="utf-8")
    if not deploy_scripts:
        print(f"WARNING: {commit} 不含 {DEPLOY_SCRIPTS}：主机上的源码包里没有 world-02 的部署脚本，"
              "部署要用合入 deploy/world-02 之后的提交构建", file=sys.stderr)
    print(json.dumps({"ok": True, "output": str(out), "tag": tag, "release": args.release, "commit": commit,
                      **manifest["files"]},
                     ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
