"""备份的加密与保留期（遗忘第一期，2026-11-28 定：每日一份、滚动保留 30 天、加密、到期销毁钥匙）。

db_backup.sh 用假的 pg_dump、pg_restore、psql（PATH 垫片）在临时目录里跑，openssl、sha256sum 用本机的；按主机的
/bin/bash 跑。不需要数据库，也不起容器。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "deploy" / "offline-release" / "db_backup.sh"
DB = "world_example"
DECRYPT = ["openssl", "enc", "-d", "-aes-256-cbc", "-md", "sha256", "-pbkdf2", "-iter", "10000"]  # 与脚本头注释同一条
SHIMS = {
    "pg_dump": '#!/bin/sh\nfor a in "$@"; do case $a in --file=*) cat "$FAKE_DUMP" > "${a#--file=}" ;; esac; done\n',
    "pg_restore": '#!/bin/sh\necho "; synthetic toc of $2"\n',
    "psql": "#!/bin/sh\ncat > /dev/null\necho ok\n",  # 身份闸照答 ok
}

pytestmark = pytest.mark.skipif(shutil.which("openssl") is None or shutil.which("sha256sum") is None,
                                reason="需要本机的 openssl 与 sha256sum")


@pytest.fixture
def box(tmp_path: Path) -> dict:
    shims = tmp_path / "bin"
    shims.mkdir()
    for name, text in SHIMS.items():
        (shims / name).write_text(text, encoding="utf-8")
        (shims / name).chmod(0o755)
    dump = tmp_path / "plain.bin"
    dump.write_bytes(os.urandom(200_000) + "合成导出".encode("utf-8"))
    backups, keys = tmp_path / "backups", tmp_path / "backup-keys"
    backups.mkdir(mode=0o700)
    keys.mkdir(mode=0o700)
    env = {"PATH": f"{shims}:/usr/bin:/bin:/usr/sbin:/sbin", "FAKE_DUMP": str(dump),
           "BACKUP_DIR": str(backups), "BACKUP_KEY_DIR": str(keys),
           "POSTGRES_EXPECTED_HOST": "db.example", "POSTGRES_EXPECTED_PORT": "5432", "POSTGRES_EXPECTED_DB": DB,
           "POSTGRES_EXPECTED_ROLE_BACKUP": "world_example_backup",
           "POSTGRES_BACKUP_URL": f"postgresql://world_example_backup:Synthetic123@db.example:5432/{DB}"}
    return {"env": env, "dump": dump, "backups": backups, "keys": keys}


def run(box: dict, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["/bin/bash", str(SCRIPT), *args], capture_output=True, text=True, check=False, env=box["env"])


def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


@pytest.mark.parametrize("subdir", [None, "world-ontology-20261128T010203Z"], ids=["daily", "h2"])
def test_a_dump_is_encrypted_with_its_own_key_and_decrypts_back_to_the_original(box, subdir) -> None:
    target, key_root = box["backups"], box["keys"]
    if subdir:
        (target / subdir).mkdir(mode=0o700)
        target = target / subdir
    done = run(box, "dump", *([subdir] if subdir else []))
    assert done.returncode == 0, done.stdout + done.stderr
    report = json.loads(done.stdout.strip().splitlines()[-1])
    name = report["dump"]
    assert report["ok"] and name.startswith(f"{DB}-") and name.endswith(".dump.enc")
    base = name.removesuffix(".dump.enc")
    encrypted, key = target / name, key_root / report["key"]
    assert report["key"] == (f"{subdir}/" if subdir else "") + f"{base}.key"
    # 导出目录里只有密文、密文的摘要和目录，没有明文与半成品；钥匙在另一个目录
    assert sorted(path.name for path in target.iterdir()) == sorted([name, f"{name}.sha256", f"{base}.dump.toc"])
    assert all(mode(path) == 0o400 for path in target.iterdir()) and mode(key) == 0o400
    original = box["dump"].read_bytes()
    ciphertext = encrypted.read_bytes()
    assert original not in ciphertext and "合成导出".encode("utf-8") not in ciphertext
    sidecar = (target / f"{name}.sha256").read_text(encoding="utf-8").split()
    assert sidecar == [hashlib.sha256(ciphertext).hexdigest(), name] and report["sha256"] == sidecar[0]
    assert report["plain_sha256"] == hashlib.sha256(original).hexdigest() and report["bytes"] == len(ciphertext)
    # 钥匙不进输出
    secret = key.read_text(encoding="utf-8").strip()
    assert len(secret) == 64 and secret not in done.stdout + done.stderr
    check = subprocess.run(["sha256sum", "-c", f"{name}.sha256"], cwd=target, capture_output=True, text=True, check=False)
    assert check.returncode == 0, check.stdout + check.stderr
    plain = subprocess.run([*DECRYPT, "-pass", f"file:{key}", "-in", str(encrypted)], capture_output=True, check=False)
    assert plain.returncode == 0 and plain.stdout == original
    if subdir:
        assert mode(key_root / subdir) == 0o700


def test_each_dump_gets_a_different_key(box, tmp_path) -> None:
    first = json.loads(run(box, "dump").stdout.strip().splitlines()[-1])
    (box["backups"] / "second").mkdir()
    second = json.loads(run(box, "dump", "second").stdout.strip().splitlines()[-1])
    assert (box["keys"] / first["key"]).read_bytes() != (box["keys"] / second["key"]).read_bytes()
    assert first["sha256"] != second["sha256"] and first["plain_sha256"] == second["plain_sha256"]


@pytest.mark.parametrize("failing", ["pg_dump", "pg_restore"])
def test_a_failed_dump_leaves_no_plaintext_and_no_key(box, failing) -> None:
    (Path(box["env"]["PATH"].split(":")[0]) / failing).write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    done = run(box, "dump")
    assert done.returncode != 0
    assert list(box["backups"].iterdir()) == [] and list(box["keys"].iterdir()) == []


def _stamp(days_ago: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days_ago)).strftime("%Y%m%dT%H%M%SZ")


def _backup(box: dict, days_ago: float, subdir: str | None = None, legacy: bool = False) -> list[Path]:
    """摆一份 days_ago 天前的导出（与脚本同名同布局）：返回它的导出侧文件与钥匙。legacy 是加密之前的明文导出，没有钥匙。"""
    base = f"{DB}-{_stamp(days_ago)}"
    folder, key_folder = box["backups"], box["keys"]
    if subdir:
        folder, key_folder = folder / subdir, key_folder / subdir
        folder.mkdir(exist_ok=True)
        key_folder.mkdir(exist_ok=True)
    dump = folder / (f"{base}.dump" if legacy else f"{base}.dump.enc")
    files = [dump, folder / f"{dump.name}.sha256", folder / f"{base}.dump.toc"]
    if not legacy:
        files.append(key_folder / f"{base}.key")
    for path in files:
        path.write_text("synthetic\n", encoding="utf-8")
        path.chmod(0o400)
    return files


def _tree(*roots: Path) -> set[Path]:
    return {path for root in roots for path in root.rglob("*") if path.is_file()}


def test_retention_plans_by_default_and_deletes_only_expired_dumps_and_their_keys_with_apply(box) -> None:
    expired = _backup(box, 31) + _backup(box, 30.01, "world-ontology-old") + _backup(box, 45, legacy=True)
    kept = _backup(box, 29.9) + _backup(box, 1, "world-ontology-new")
    stray = box["backups"] / "notes.txt"   # 名字不是导出的文件不碰，再旧也不碰
    stray.write_text("x", encoding="utf-8")
    os.utime(stray, (0, 0))
    before = _tree(box["backups"], box["keys"])
    assert before == set(expired) | set(kept) | {stray}

    plan = run(box, "prune")
    assert plan.returncode == 0, plan.stdout + plan.stderr
    *items, summary = [json.loads(line) for line in plan.stdout.strip().splitlines()]
    assert _tree(box["backups"], box["keys"]) == before  # 只出计划，什么都没删
    assert summary["ok"] and summary["applied"] is False and summary["retention_days"] == 30
    assert (summary["dumps"], summary["keys"]) == (3, 2)
    assert {item["plan"] for item in items} == {"delete"}
    planned = {(item["kind"], item["path"]) for item in items}
    assert planned == {("dump", str(path.relative_to(box["backups"]))) for path in expired if path.name.endswith((".dump", ".dump.enc"))} \
        | {("key", str(path.relative_to(box["keys"]))) for path in expired if path.suffix == ".key"}

    applied = run(box, "prune", "--apply")
    assert applied.returncode == 0, applied.stdout + applied.stderr
    *items, summary = [json.loads(line) for line in applied.stdout.strip().splitlines()]
    assert summary["applied"] is True and (summary["dumps"], summary["keys"]) == (3, 2)
    assert {(item["deleted"], item["path"]) for item in items} == planned
    assert _tree(box["backups"], box["keys"]) == set(kept) | {stray}
    again = json.loads(run(box, "prune", "--apply").stdout.strip().splitlines()[-1])
    assert (again["dumps"], again["keys"]) == (0, 0)  # 再跑一遍无事可做


def test_retention_deletes_what_an_interrupted_dump_left_behind_by_the_time_in_its_name(box) -> None:
    """导出被 kill -9 时 trap 不跑：明文、半截密文和钥匙的 .partial 留在盘上，到期一样删，没到期的不碰。"""
    def leave(days_ago: float, subdir: str = "world-ontology-run") -> list[Path]:
        base = f"{DB}-{_stamp(days_ago)}"
        (box["backups"] / subdir).mkdir(exist_ok=True)
        (box["keys"] / subdir).mkdir(exist_ok=True)
        files = [box["backups"] / subdir / f"{base}.dump.partial", box["backups"] / subdir / f"{base}.dump.enc.partial",
                 box["keys"] / subdir / f"{base}.key.partial", box["backups"] / f"{base}.dump.partial"]
        toc = box["backups"] / subdir / f"{base}.dump.toc"  # pg_restore --list 已写完、还没加密时被杀
        for path in [*files, toc]:
            path.write_text("synthetic\n", encoding="utf-8")
        return files, toc
    (expired, _), (kept, kept_toc) = leave(31), leave(1)
    applied = run(box, "prune", "--apply")
    assert applied.returncode == 0, applied.stdout + applied.stderr
    summary = json.loads(applied.stdout.strip().splitlines()[-1])
    assert summary["partials"] == len(expired) and (summary["dumps"], summary["keys"]) == (0, 0)
    assert _tree(box["backups"], box["keys"]) == {*kept, kept_toc}


def test_retention_needs_no_database_and_takes_its_days_from_the_environment(box) -> None:
    _backup(box, 8)
    box["env"] = {key: value for key, value in box["env"].items() if not key.startswith("POSTGRES_")}
    box["env"]["BACKUP_RETENTION_DAYS"] = "7"
    summary = json.loads(run(box, "prune").stdout.strip().splitlines()[-1])
    assert summary["retention_days"] == 7 and (summary["dumps"], summary["keys"]) == (1, 1)


@pytest.mark.parametrize(("args", "env", "problem"), [
    (("prune", "--app"), {}, "usage"),
    (("prune", "--apply", "extra"), {}, "usage"),
    (("prune",), {"BACKUP_RETENTION_DAYS": "0"}, "retention_days_shape"),
    (("prune",), {"BACKUP_RETENTION_DAYS": "30d"}, "retention_days_shape"),
    (("prune",), {"BACKUP_KEY_DIR": "/nonexistent-backup-keys"}, "backup_dirs_missing"),
    (("dump",), {"BACKUP_KEY_DIR": "/nonexistent-backup-keys"}, "backup_keys_dir_not_writable"),
])
def test_retention_and_dump_refuse_what_they_do_not_understand(box, args, env, problem) -> None:
    _backup(box, 40)
    before = _tree(box["backups"], box["keys"])
    box["env"].update(env)
    done = run(box, *args)
    assert done.returncode == 2 and json.loads(done.stdout.strip().splitlines()[-1])["problem"] == problem
    assert _tree(box["backups"], box["keys"]) == before
