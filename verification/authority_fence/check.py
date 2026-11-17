"""Run TLC on the authority-fence model and compare every config with its `expect:` line.

AuthorityFence.cfg is the code as written and must pass. Each mutations/*.cfg turns one
guard off and must break the rule that guard protects. gaps/*.cfg records known gaps that
the code does not promise to close; they are expected to break until someone closes them.

Usage: uv run python verification/authority_fence/check.py [--trace] [NAME ...]
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SPEC = HERE / "AuthorityFence.tla"
# The pinned TLC: mise installs it locally; .github/workflows/authority-fence.yml downloads the same URL and checks
# the same sha256, reading both from here.
TLC_VERSION = "1.7.4"
TLC_URL = f"https://github.com/tlaplus/tlaplus/releases/download/v{TLC_VERSION}/tla2tools.jar"
TLC_SHA256 = "936a262061c914694dfd669a543be24573c45d5aa0ff20a8b96b23d01e050e88"
TLC_TOOL = f"http:tla2tools[url={TLC_URL},checksum=sha256:{TLC_SHA256}]@{TLC_VERSION}"
JAVA_TOOL = "java@zulu-21.50.19.0"


def tools() -> tuple[str, str]:
    """TLA2TOOLS / JAVA override; otherwise the pinned mise installs. Never installs anything."""
    jar, java = os.environ.get("TLA2TOOLS"), os.environ.get("JAVA")
    env = {**os.environ, "MISE_CEILING_PATHS": str(HERE)}
    try:
        if not jar:
            where = subprocess.run(["mise", "where", TLC_TOOL], capture_output=True, text=True, env=env, cwd=HERE, check=False)
            jar = str(Path(where.stdout.strip()) / "tla2tools.jar") if where.returncode == 0 else ""
        if not java:
            which = subprocess.run(["mise", "which", "java", "--tool", JAVA_TOOL],
                                   capture_output=True, text=True, env=env, cwd=HERE, check=False)
            java = which.stdout.strip() if which.returncode == 0 else ""
    except FileNotFoundError:
        jar, java = jar or "", java or ""
    if not jar or not Path(jar).is_file() or not java:
        sys.exit(f"找不到 TLC 或 Java。安装：mise install '{JAVA_TOOL}' '{TLC_TOOL}'\n"
                 "或者设 TLA2TOOLS=<tla2tools.jar 路径> 与 JAVA=<java 路径>（Java 11 及以上）。")
    return jar, java


def configs(names: list[str]) -> list[Path]:
    found = [HERE / "AuthorityFence.cfg", *sorted((HERE / "mutations").glob("*.cfg")),
             *sorted((HERE / "gaps").glob("*.cfg"))]
    if not names:
        return found
    picked = [cfg for cfg in found if cfg.stem in names or str(cfg.relative_to(HERE)) in names]
    if len(picked) != len(set(names)):
        sys.exit("不认识的配置名：" + ", ".join(sorted(set(names) - {c.stem for c in picked})))
    return picked


def expectation(cfg: Path) -> str:
    match = re.search(r"^\\\*\s*expect:\s*(pass|violates\s+\w+)\s*$", cfg.read_text(encoding="utf-8"), re.MULTILINE)
    if not match:
        sys.exit(f"{cfg.relative_to(HERE)} 缺少 `\\* expect: pass` 或 `\\* expect: violates <规则>` 一行")
    return " ".join(match.group(1).split())


def listed_properties(cfg: Path) -> list[str]:
    """Names under PROPERTIES; TLC reports a liveness break without naming the property."""
    names, inside = [], False
    for line in cfg.read_text(encoding="utf-8").splitlines():
        word = line.strip()
        if re.fullmatch(r"[A-Z_]+", word):
            inside = word in {"PROPERTY", "PROPERTIES"}
        elif inside and word and not word.startswith("\\*"):
            names += word.split()
    return names


def outcome(output: str, cfg: Path) -> str:
    if "Model checking completed. No error has been found." in output:
        return "pass"
    for pattern in (r"Error: Invariant (\w+) is violated", r"Error: Action property (\w+)",
                    r"Error: The property (\w+)"):
        match = re.search(pattern, output)
        if match:
            return f"violates {match.group(1)}"
    if "Error: Temporal properties were violated" in output:
        props = listed_properties(cfg)
        return f"violates {props[0]}" if len(props) == 1 else "violates <temporal>"
    if "Error: Deadlock reached" in output:
        return "violates Deadlock"
    return "error"


def trace(output: str) -> str:
    """The counterexample part of TLC's output: from the first Error line to the state count."""
    start = output.find("Error:")
    end = output.rfind("\n", start, output.find("states generated", start))
    return output[start:end if end > 0 else None].rstrip() if start >= 0 else output[-4000:]


def run(cfg: Path, jar: str, java: str) -> tuple[str, str, float]:
    with tempfile.TemporaryDirectory(prefix="authority-fence-") as tmp:
        # TLC writes states/ and *_TTrace_*.tla next to the spec; keep the checkout clean.
        shutil.copy(SPEC, tmp)
        shutil.copy(cfg, Path(tmp) / "MC.cfg")
        started = time.monotonic()
        proc = subprocess.run(
            [java, "-XX:+UseParallelGC", f"-Djava.io.tmpdir={tmp}", "-cp", jar, "tlc2.TLC",
             "-workers", "auto", "-cleanup", "-config", "MC.cfg", SPEC.name],
            capture_output=True, text=True, cwd=tmp, check=False)
        output = proc.stdout + proc.stderr
        return outcome(output, cfg), output, time.monotonic() - started


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("names", nargs="*", help="只跑这些配置（文件名去掉 .cfg，如 AuthorityFence PostUnderFence）")
    parser.add_argument("--trace", action="store_true", help="打印每个出错配置的反例")
    args = parser.parse_args()
    jar, java = tools()
    failed = 0
    for cfg in configs(args.names):
        want = expectation(cfg)
        got, output, seconds = run(cfg, jar, java)
        states = re.search(r"([\d,]+) distinct states found", output)
        ok = got == want
        failed += not ok
        print(f"{'OK  ' if ok else 'FAIL'} {cfg.relative_to(HERE)!s:42} 期望 {want:34} 实际 {got:34} "
              f"{states.group(1) if states else '?':>7} 状态 {seconds:4.1f}s")
        if not ok and got == "error":
            print(output[-4000:])
        elif got != "pass" and (args.trace or not ok):
            print(trace(output) + "\n")
    print("全部符合预期" if not failed else f"{failed} 个配置与预期不符")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
