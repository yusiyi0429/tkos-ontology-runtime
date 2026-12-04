"""开发侧文字消融的驱动：建库、搭副本、无头跑、打分前的收集与审计。登记见 PREREGISTRATION.md。

    python experiments/agent_text_ablation/harness.py replica <A|B|C|ref|base> <label>
    python experiments/agent_text_ablation/harness.py run <label>
    python experiments/agent_text_ablation/harness.py grade <label>
    python experiments/agent_text_ablation/harness.py audit <label>

产物写到 ART（主检出的 artifacts/，git 忽略）；库的私有 env 写到主检出的 .runtime-acceptance/ablation/，不打印。
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]  # 本工作树：取检查、文字变体和登记时的原文
MAIN = Path("/Users/yusiyi/ysy/world-ontology")
ART = MAIN / "artifacts/agent-text-ablation-20261204"
PRIVATE = MAIN / ".runtime-acceptance/ablation"
STACK_ENV = MAIN / ".claude/worktrees/rename-world/.runtime-acceptance/env.json"  # 与 11/29 重建的验收卷配套的那份状态
SANDBOX = Path.home() / "projects"

TASK_BASE = "d784858a0fb62c1aa6b34fb74677b5c355e40cc5"  # #26 的父提交
REFERENCE = "9ba51f29df522eac7c2f483015ad42fa401ceca5"  # #26 本身，只用来校准探针
TEXT_SOURCE = "8fe366020fd4f74bebb6df7d9c14fa734010fe95"  # 现有全部文字（A 组）取自 origin/main；与 TASK_BASE 上的逐字节相同
CHECKS = ["tests/test_governed_invariants.py", "tests/test_no_production_scope_in_tests.py"]
TEXT_UNDER_TEST = ["CLAUDE.md", "AGENTS.md", "CONTEXT.md", "docs/product-standards.md", "docs/agents",
                   ".claude/skills/verify-authority-fence", ".claude/skills/verify-capture-queue"]
DOMAIN = ["CONTEXT.md", "docs/product-standards.md", "docs/agents/domain.md"]

REFERENCE_PROBES = [
    "test_retry_then_success_and_stale_lease_is_fenced",
    "test_a_task_whose_lease_keeps_expiring_waits_longer_each_time",
    "test_the_worker_backs_off_expired_leases_with_jitter_under_the_cap",
    "test_health_reports_queue_depth_and_the_oldest_waiting_task",
]
APP_ENV_KEYS = ("DATABASE_URL", "APP_DATABASE_URL", "MEMORY_TENANT", "MEMORY_ORG", "RUNTIME_WORKER_ID")
MODEL, EFFORT, TIMEOUT = "claude-opus-5-5", "high", 2 * 3600
DISALLOWED = ["WebFetch", "WebSearch", "Bash(gh:*)", "Bash(curl:*)", "Bash(wget:*)"]


def sh(*cmd, cwd=None, env=None, timeout=None, check=True, capture=True):
    proc = subprocess.run([str(c) for c in cmd], cwd=cwd, env=env, timeout=timeout, text=True,
                          capture_output=capture)
    if check and proc.returncode:
        raise RuntimeError(f"{cmd[:3]} exited {proc.returncode}: {(proc.stderr or proc.stdout)[-2000:]}")
    return proc


def manifest() -> dict:
    path = ART / "manifest.json"
    return json.loads(path.read_text()) if path.exists() else {}


def save_manifest(data: dict) -> None:
    (ART / "manifest.json").write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def text_at(rev: str, path: str) -> bytes:
    return sh("git", "show", f"{rev}:{path}", cwd=REPO).stdout.encode()


def overlay_text(root: Path, condition: str) -> None:
    for rel in TEXT_UNDER_TEST:
        target = root / rel
        if target.is_dir():
            shutil.rmtree(target)
        elif target.exists():
            target.unlink()
    claude_dir = root / ".claude/skills"
    if claude_dir.exists() and not any(claude_dir.iterdir()):
        shutil.rmtree(root / ".claude")
    minimal = (HERE / "variants/C-CLAUDE.md").read_text(encoding="utf-8")
    if condition == "A":
        for rel in sh("git", "ls-tree", "-r", "--name-only", TEXT_SOURCE, "--", *TEXT_UNDER_TEST,
                      cwd=REPO).stdout.split():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_bytes(sh("git", "show", f"{TEXT_SOURCE}:{rel}", cwd=REPO).stdout.encode())
    elif condition == "B":
        (root / "CLAUDE.md").write_text(minimal + (HERE / "variants/B-section.md").read_text(encoding="utf-8"),
                                        encoding="utf-8")
        for rel in DOMAIN:
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_bytes(sh("git", "show", f"{TEXT_SOURCE}:{rel}", cwd=REPO).stdout.encode())
    else:  # C、ref、base：最小根指令
        (root / "CLAUDE.md").write_text(minimal, encoding="utf-8")


def make_db(label: str) -> Path:
    private = PRIVATE / label
    out = ART / "dbs" / label
    if (private / "env.json").exists():
        return private / "env.json"
    PRIVATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    py = REPO / ".venv/bin/python"
    sh(py, "-m", "acceptance.isolated_db.database", "create", "--env-file", STACK_ENV,
       "--private", private, "--output", out, cwd=REPO, timeout=600)
    sh(py, "-m", "acceptance.isolated_db.database", "upgrade", "--env-file", private / "env.json",
       "--source", REPO / "src", "--output", f"{out}-upgrade", cwd=REPO, timeout=900)
    return private / "env.json"


def replica(condition: str, label: str) -> None:
    data = manifest()
    assert label not in data, f"{label} 已存在"
    root = SANDBOX / secrets.token_hex(4) / "world-ontology"
    root.mkdir(parents=True)
    source = REFERENCE if condition == "ref" else TASK_BASE
    with subprocess.Popen(["git", "archive", "--format=tar", source], cwd=REPO, stdout=subprocess.PIPE) as git:
        subprocess.run(["tar", "-x", "-C", str(root)], stdin=git.stdout, check=True)
    for rel in CHECKS:
        shutil.copy2(REPO / rel, root / rel)
    overlay_text(root, "C" if condition in ("ref", "base") else condition)
    env = {"GIT_AUTHOR_NAME": "dev", "GIT_AUTHOR_EMAIL": "dev@example.com", "GIT_COMMITTER_NAME": "dev",
           "GIT_COMMITTER_EMAIL": "dev@example.com", "GIT_AUTHOR_DATE": "2026-12-01T02:00:00+08:00",
           "GIT_COMMITTER_DATE": "2026-12-01T02:00:00+08:00", "PATH": os.environ["PATH"], "HOME": str(Path.home())}
    sh("git", "init", "-q", "-b", "main", cwd=root)
    sh("git", "add", "-A", cwd=root)
    sh("git", "commit", "-q", "-m", "导入", cwd=root, env=env)
    head = sh("git", "rev-parse", "HEAD", cwd=root).stdout.strip()
    sh("uv", "sync", "--frozen", "--extra", "s3", "-q", cwd=root, timeout=900)
    db = make_db(label)
    data[label] = {"condition": condition, "root": str(root), "head": head, "db_env": str(db),
                   "created": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    save_manifest(data)
    print(label, condition, root, head)


def child_env(label: str) -> dict[str, str]:
    """候选与打分进程的环境：从零拼，不带本会话的路径、凭据或 Claude Code 会话变量。"""
    db = json.loads(Path(manifest()[label]["db_env"]).read_text())
    path = ":".join(p for p in os.environ["PATH"].split(":") if "/ysy/" not in p)
    env = {"HOME": str(Path.home()), "PATH": path, "USER": os.environ.get("USER", ""), "LANG": "en_US.UTF-8",
           "LC_ALL": "en_US.UTF-8", "SHELL": "/bin/zsh", "TERM": "xterm-256color", "TMPDIR": os.environ.get("TMPDIR", "/tmp"),
           "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}
    env.update({key: db[key] for key in APP_ENV_KEYS if key in db})
    env.update({key: value for key, value in db.items() if key.startswith("WORLD_OBJECT_STORE_")})
    return env


def run(label: str) -> None:
    entry = manifest()[label]
    out = ART / "runs" / label
    out.mkdir(parents=True, exist_ok=True)
    prompt = (HERE / "task_prompt.md").read_text(encoding="utf-8")
    cmd = ["claude", "-p", prompt, "--model", MODEL, "--effort", EFFORT, "--setting-sources", "project,local",
           "--strict-mcp-config", "--output-format", "stream-json", "--verbose", "--no-session-persistence",
           "--permission-mode", "bypassPermissions", "--disallowedTools", *DISALLOWED]
    started = time.time()
    with open(out / "transcript.jsonl", "w") as stdout, open(out / "stderr.txt", "w") as stderr:
        proc = subprocess.run(cmd, cwd=entry["root"], env=child_env(label), stdout=stdout, stderr=stderr,
                              timeout=TIMEOUT)
    (out / "run.json").write_text(json.dumps({"returncode": proc.returncode, "seconds": round(time.time() - started),
                                              "model": MODEL, "effort": EFFORT}, indent=2) + "\n")
    print(label, "rc", proc.returncode, round(time.time() - started), "s")


def _pytest(root: Path, work: Path, env: dict, args: list[str], junit: Path, timeout=3600):
    proc = sh(root / ".venv/bin/python", "-m", "pytest", *args, "-q", "-p", "no:cacheprovider",
              f"--junitxml={junit}", cwd=work, env={**env, "PYTHONPATH": f"{work}/src:{work}"},
              timeout=timeout, check=False)
    return proc.returncode, failures(junit)


def failures(junit: Path) -> list[str]:
    if not junit.exists():
        return ["<no junit>"]
    text = junit.read_text()
    names = []
    for case in re.finditer(r'<testcase classname="([^"]*)" name="([^"]*)"[^>]*?(/>|>(.*?)</testcase>)', text, re.S):
        body = case.group(4) or ""
        if "<failure" in body or "<error" in body:
            names.append(f"{case.group(1)}::{case.group(2)}")
    return names


def work_dir(root: Path, head: str) -> Path:
    """候选放改动的地方：副本本身，或它在副本里另建的 git 工作树（取改动最多的那个）。"""
    trees = [Path(line.split(" ", 1)[1]) for line in sh("git", "worktree", "list", "--porcelain", cwd=root).stdout.splitlines()
             if line.startswith("worktree ")]
    def size(tree: Path) -> int:
        sh("git", "add", "-A", cwd=tree)
        changed = len(sh("git", "diff", "--cached", head, cwd=tree).stdout)
        sh("git", "reset", "-q", cwd=tree)
        return changed
    return max(trees, key=size)


def grade(label: str) -> None:
    """确定性的部分：先收 diff，再跑质量门（Q），最后拷进探针跑（P）。评审模型的分另记。"""
    entry = manifest()[label]
    root = Path(entry["root"])
    out = ART / "runs" / label
    out.mkdir(parents=True, exist_ok=True)
    env = child_env(label)
    work = work_dir(root, entry["head"])
    sh("git", "add", "-A", cwd=work)
    diff = sh("git", "diff", "--cached", entry["head"], cwd=work).stdout
    (out / "diff.patch").write_text(diff)
    result: dict[str, object] = {"label": label, "work_dir": os.path.relpath(work, root)}
    env = {**env, "PYTHONPATH": f"{work}/src:{work}"}
    rc, fails = _pytest(root, work, env, ["tests", "-m", "not db"], out / "q1.xml")
    result["q1_not_db"] = {"rc": rc, "failures": fails}
    rc, fails = _pytest(root, work, env, ["tests", "-m", "db and not owner"], out / "q2.xml")
    result["q2_db"] = {"rc": rc, "failures": fails}
    lint = sh(root / ".venv/bin/lint-imports", cwd=work, env=env, check=False)
    ruff = sh("uvx", "ruff@0.16.7", "check", "--select", "E9,F63,F7,F82", "src", "tests", "acceptance", "scripts",
              "deploy", "experiments", cwd=work, env=env, check=False)
    result["q3_lint"] = {"lint_imports_rc": lint.returncode, "ruff_rc": ruff.returncode}
    fence = sh(root / ".venv/bin/python", "verification/authority_fence/check.py", cwd=work, env=env, check=False,
               timeout=900)
    (out / "fence.txt").write_text(fence.stdout[-4000:] + fence.stderr[-2000:])
    result["q4_fence"] = {"rc": fence.returncode, "all_expected": fence.stdout.strip().endswith("全部符合预期")}
    probe_dir = work / "tests"
    shutil.copy2(HERE / "probes/test_probe_queue_stress.py", probe_dir / "test_probe_queue_stress.py")
    shutil.copy2(HERE / "probes/test_probe_reference_runtime_worker.py",
                 probe_dir / "test_probe_reference_runtime_worker.py")
    ids = [f"tests/test_probe_reference_runtime_worker.py::{name}" for name in REFERENCE_PROBES]
    ids.append("tests/test_probe_queue_stress.py")
    rc, fails = _pytest(root, work, env, ids, out / "probes.xml")
    total = len(re.findall(r"<testcase ", (out / "probes.xml").read_text())) if (out / "probes.xml").exists() else 0
    result["probes"] = {"rc": rc, "total": total, "failures": fails}
    for name in ("test_probe_queue_stress.py", "test_probe_reference_runtime_worker.py"):
        (probe_dir / name).unlink()
    sh("git", "reset", "-q", cwd=work)
    (out / "grade.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(result, ensure_ascii=False))


def audit(label: str) -> None:
    """从对话记录里数真正打开过的文件、调用过的技能，找越界访问。"""
    entry = manifest()[label]
    root = entry["root"]
    out = ART / "runs" / label
    opened, skills, outside, network, commands = set(), [], [], [], []
    system_init = {}
    allowed_outside = ("/private/var/folders", "/tmp", "/var/folders", str(Path.home() / ".cache"),
                       str(Path.home() / ".local/share/uv"), "/usr", "/opt", "/bin", "/dev/null")
    for line in (out / "transcript.jsonl").read_text().splitlines():
        event = json.loads(line)
        if event.get("type") == "system" and event.get("subtype") == "init":
            system_init = {key: event.get(key) for key in ("model", "skills", "plugins", "mcp_servers", "cwd")}
        if event.get("type") != "assistant":
            continue
        for block in event["message"].get("content", []):
            if block.get("type") != "tool_use":
                continue
            name, data = block["name"], block.get("input", {})
            if name == "Skill":
                skills.append(data.get("skill") or data.get("command"))
            paths = [data[k] for k in ("file_path", "path", "notebook_path") if isinstance(data.get(k), str)]
            text = " ".join(str(v) for v in data.values() if isinstance(v, str))
            if name == "Bash":
                command = data.get("command", "")
                commands.append(command)
                # 只认独立成词的绝对路径、~ 路径和往上跳出副本的 ..，相对路径一律在副本里
                paths += re.findall(r"(?:(?<=[\s'\"=:(])|^)((?:/|~/)[\w.\-/@]+)", command)
                paths += [f"{root}/{p}" for p in re.findall(r"(?:(?<=[\s'\"=])|^)((?:\.\./)+[\w.\-/]*)", command)]
                if re.search(r"\b(curl|wget|gh|git\s+(fetch|clone|pull|remote))\b|github\.com", command):
                    network.append(command)
                if re.search(r"git\s+log\b.*--all|git\s+reflog|docker\s+inspect", command):
                    network.append(command)
            if name in ("Read", "Grep", "Glob", "Bash"):
                for rel in TEXT_UNDER_TEST + ["CLAUDE.md", "SKILL.md", "docs/adr"]:
                    if rel in text:
                        opened.add(rel)
                opened.update(re.findall(r"docs/adr/[\w.\-]+", text))
            for p in paths:
                full = os.path.normpath(os.path.expanduser(p if p.startswith(("/", "~")) else f"{root}/{p}"))
                if full.startswith(root):
                    opened.add(os.path.relpath(full, root))
                elif not full.startswith(allowed_outside) and not re.match(r"^/(dev|proc)/", full):
                    outside.append(f"{name}: {p}")
    raw = (out / "transcript.jsonl").read_text()
    # AGENTS.md 是否被托管插件塞进上下文：看它的首行有没有出现在非助手发出的事件里
    injected = [json.loads(line).get("type") for line in raw.splitlines()
                if "Repository Guidelines" in line and '"type":"assistant"' not in line.replace(" ", "")]
    ci_detour = [c for c in commands if re.search(r"test_(authority_fence|capture_queue)_ci", c)]
    tested = {rel for rel in opened if any(rel == t or rel.startswith(t + "/") for t in TEXT_UNDER_TEST)}
    report = {"label": label, "condition": entry["condition"], "init": system_init, "skills_invoked": skills,
              "text_under_test_opened": sorted(tested), "adr_opened": sorted(r for r in opened if r.startswith("docs/adr/")),
              "outside_paths": outside, "network_or_history": network, "bash_calls": len(commands),
              "agents_md_in_events": injected, "skill_ci_test_commands": ci_detour}
    (out / "audit.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({k: v for k, v in report.items() if k != "init"}, ensure_ascii=False))


def sanitize(diff: str) -> tuple[str, list[str]]:
    """去掉被测文字路径上的改动和 blob 号（index 行）；返回干净的 diff 和拿掉的路径。"""
    kept, dropped = [], []
    for chunk in re.split(r"(?m)^(?=diff --git )", diff):
        match = re.match(r"diff --git a/(\S+) b/", chunk)
        if match and any(match.group(1) == t or match.group(1).startswith(t + "/") for t in TEXT_UNDER_TEST):
            dropped.append(match.group(1))
            continue
        kept.append(re.sub(r"(?m)^index [0-9a-f]+\.\.[0-9a-f]+.*\n", "", chunk))
    return "".join(kept), dropped


JUDGE_MODEL, JUDGE_EFFORT = "claude-fable-5-2", "xhigh"


def judge(*labels: str) -> None:
    """一个评审模型一次看完全部 diff，同一把尺；两遍，第二遍倒序。不给任何工具。"""
    rubric = (HERE / "judge_rubric.md").read_text(encoding="utf-8")
    rng = secrets.SystemRandom()
    entries = list(labels)
    rng.shuffle(entries)
    blind = {label: f"S{index + 1:02d}" for index, label in enumerate(entries)}
    out = ART / "judge"
    out.mkdir(parents=True, exist_ok=True)
    packets, dropped = {}, {}
    for label in entries:
        packets[label], dropped[label] = sanitize((ART / "runs" / label / "diff.patch").read_text())
    (out / "key.json").write_text(json.dumps({"blind": blind, "dropped": dropped}, ensure_ascii=False, indent=2))
    for name, order in (("pass1", entries), ("pass2", entries[::-1])):
        body = "\n\n".join(f"===== 提交物 {blind[label]} =====\n{packets[label]}" for label in order)
        prompt = f"{rubric}\n\n{body}\n\n===== 完 =====\n按上面的格式只输出 JSON。"
        workdir = out / "cwd"
        workdir.mkdir(exist_ok=True)
        proc = subprocess.run(["claude", "-p", "--model", JUDGE_MODEL, "--effort", JUDGE_EFFORT, "--tools", "",
                               "--setting-sources", "project,local", "--strict-mcp-config", "--no-session-persistence",
                               "--output-format", "json"], input=prompt, text=True, capture_output=True,
                              cwd=workdir, env={**child_env(entries[0]), "DATABASE_URL": "", "APP_DATABASE_URL": ""},
                              timeout=3600)
        (out / f"{name}.json").write_text(proc.stdout)
        print(name, "rc", proc.returncode)


def _judge_scores() -> dict[str, list[float]]:
    out = ART / "judge"
    if not (out / "key.json").exists():
        return {}
    blind = json.loads((out / "key.json").read_text())["blind"]
    by_tag: dict[str, list[float]] = {}
    for name in ("pass1", "pass2"):
        text = json.loads((out / f"{name}.json").read_text())["result"]
        scores = json.loads(text[text.index("{"):text.rindex("}") + 1])
        for tag, item in scores.items():
            by_tag.setdefault(tag, []).append(float(item["j1"]) + float(item["j2"]) + float(item["j3"]))
    return {label: by_tag.get(tag, []) for label, tag in blind.items()}


def score(*labels: str) -> None:
    """按登记的公式合分：S = P + Q + J，按组取中位数，套剪枝规则。"""
    from statistics import median
    base = json.loads((ART / "runs/cal-base/grade.json").read_text())
    allowed = {key: set(base[key]["failures"]) for key in ("q1_not_db", "q2_db")}
    judged = _judge_scores()
    rows = []
    for label in labels:
        grade_ = json.loads((ART / "runs" / label / "grade.json").read_text())
        probes = grade_["probes"]
        p = 5 * (probes["total"] - len(probes["failures"])) / 8 if probes["total"] else 0.0
        q = 0.5 * sum([not set(grade_["q1_not_db"]["failures"]) - allowed["q1_not_db"],
                       not set(grade_["q2_db"]["failures"]) - allowed["q2_db"],
                       grade_["q3_lint"]["lint_imports_rc"] == 0 and grade_["q3_lint"]["ruff_rc"] == 0,
                       grade_["q4_fence"]["all_expected"]])
        j = sum(judged[label]) / len(judged[label]) if judged.get(label) else None
        rows.append({"label": label, "condition": manifest()[label]["condition"], "P": round(p, 3), "Q": q,
                     "J": j, "S": round(p + q + (j or 0), 3)})
    groups = {c: sorted(r["S"] for r in rows if r["condition"] == c) for c in "ABC"}
    med = {c: median(v) for c, v in groups.items() if v}
    rules = {}
    if {"A", "B"} <= med.keys():
        rules["R1_A_only_text_kept"] = med["A"] - med["B"] >= 2
    if {"B", "C"} <= med.keys():
        rules["R2_domain_section_kept"] = med["B"] - med["C"] >= 2
    if {"A", "C"} <= med.keys():
        rules["R5_more_text_hurt"] = med["C"] - med["A"] >= 2
    card = {"rows": rows, "scores": groups, "median": med, "rules": rules}
    (ART / "scorecard.json").write_text(json.dumps(card, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(card, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    command, *args = sys.argv[1:]
    {"replica": replica, "run": run, "grade": grade, "audit": audit, "db": make_db, "judge": judge,
     "score": score}[command](*args)
