"""app-host-1 上两个定时任务的模板（deploy/world-02/ops/*/run.sh）用自己目录下的那对 Langfuse 钥匙，不挂服务容器那份私钥（O3a）。

模板写死了主机路径、要 docker 和库，跑不起来；这里按文本核：bash 语法对，挂进一次性容器的钥匙从哪个主机文件来。
"""
from __future__ import annotations

from pathlib import Path
import re
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
JOBS = {name: ROOT / "deploy" / "world-02" / "ops" / name / "run.sh" for name in ("rule-scores", "langfuse-daily")}
# 容器里脚本读钥匙的地方（publish.py、lf_common.py 的 KEYS 下 <项目>.public-key、<项目>.secret-key）
INSIDE = {"public": "$KEYS/tkos-prod-world-ontology.public-key", "secret": "$KEYS/tkos-prod-world-ontology.secret-key"}


def mounts(text: str) -> list[tuple[str, str]]:
    """文本里每个 -v "<主机>:<容器>:ro" 的 (主机, 容器)，头注释里的补跑命令也算。"""
    return re.findall(r'-v "([^":]+):([^":]+):ro"', text)


@pytest.mark.parametrize("job", sorted(JOBS))
def test_the_job_mounts_the_key_pair_from_its_own_directory(job):
    text = JOBS[job].read_text(encoding="utf-8")
    assert f"JOB=$APP/ops/{job}\n" in text
    keys = [(host, inside) for host, inside in mounts(text) if inside in INSIDE.values()]
    assert keys, "没找到挂钥匙的 -v"
    assert {inside: host for host, inside in keys} == {INSIDE["public"]: "$JOB/langfuse-public-key",
                                                       INSIDE["secret"]: "$JOB/langfuse-secret-key"}
    # 每一处 docker run（含头注释里的补跑命令）公钥、私钥都挂了，且都从本任务目录来
    assert len(keys) == 2 * len(re.findall(r"docker run --rm ", text))
    # 服务容器那份私钥不再挂给定时任务
    assert [host for host, _ in mounts(text) if "secrets/" in host] == []


@pytest.mark.parametrize("job", sorted(JOBS))
def test_the_secret_key_only_goes_into_the_container_as_a_read_only_file(job):
    text = JOBS[job].read_text(encoding="utf-8")
    # 不经环境变量、不进命令行：私钥文件只出现在 -v 挂载里，另外只有一处看它在不在（[ -f … ]，不读内容）
    lines = [line for line in text.splitlines() if "langfuse-secret-key" in line and not line.lstrip().startswith("#")]
    assert lines and all(re.search(r'-v "\$JOB/langfuse-secret-key:[^"]+:ro"', line)
                         or line.startswith('[ -f "$JOB/langfuse-secret-key" ] ||') for line in lines)
    assert not re.search(r"(?i)(-e|--env)\s+\S*SECRET", text)
    assert "cat \"$JOB/langfuse-secret-key\"" not in text


@pytest.mark.parametrize("job", sorted(JOBS))
def test_the_job_stops_before_docker_if_its_secret_key_file_is_missing(job):
    # 文件不在时 docker run -v 会在主机上建一个同名的空目录，之后放不进私钥
    lines = JOBS[job].read_text(encoding="utf-8").splitlines()
    guard = next(i for i, line in enumerate(lines) if line.startswith('[ -f "$JOB/langfuse-secret-key" ] ||'))
    assert "exit 1" in lines[guard]
    assert guard < min(i for i, line in enumerate(lines) if line.startswith("docker run "))


@pytest.mark.parametrize("job", sorted(JOBS))
def test_the_header_says_the_key_pair_is_the_jobs_own(job):
    header = "\n".join(line for line in JOBS[job].read_text(encoding="utf-8").splitlines() if line.startswith("#"))
    assert "langfuse-secret-key" in header and "不是服务容器那对" in header


@pytest.mark.skipif(shutil.which("bash") is None, reason="没有 bash")
@pytest.mark.parametrize("job", sorted(JOBS))
def test_the_template_is_valid_bash(job):
    result = subprocess.run(["bash", "-n", str(JOBS[job])], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
