#!/usr/bin/env python3
"""已发版本的旧客户端遇到 503 SERVICE_BUSY 时，行为和遇到旧服务端的 503 EVIDENCE_UNAVAILABLE 一样（X1）。

做法：同一套合成过载，先打基线服务端（合并本改动之前的源码，从 git 检出到临时目录），再打当前源码的服务端；
每一次都用旧客户端（从发版 tag 或提交检出到临时目录的本机 MCP、World Capture 宿主的连接模块）去读和写。
比较两边：工具是否报错、宿主的错误分类应当相同，只有错误码和多出来的提示字段不同。

过载有两种，都在服务端进程里用小上限造出来（锁等 0.5 秒、池等 2 秒），不是长时间负载：
lock 是这家公司的 scope 栅栏被占住，请求等锁超时；
pool 是连接池只有一个连接，被一个在等栅栏的请求占着，后来的请求借不到连接。

分两步，因为播种要迁移所有者，而服务端和占锁都必须是应用角色：

    python3 acceptance/runtime/infra.py run --migration -- .venv/bin/python acceptance/service_busy/old_clients.py seed --state STATE.json
    python3 acceptance/runtime/infra.py run -- .venv/bin/python acceptance/service_busy/old_clients.py check --state STATE.json

STATE.json 存合成 scope 的凭证，放在 0700 的目录里，用完删除；脚本不打印凭证。比较通过退出 0，有不同退出 1。
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

import anyio  # noqa: E402
import httpx  # noqa: E402
from mcp import ClientSession, StdioServerParameters  # noqa: E402
from mcp.client.stdio import stdio_client  # noqa: E402
import psycopg  # noqa: E402
from psycopg.rows import dict_row  # noqa: E402

from memory_service_runtime.governed import bootstrap, db  # noqa: E402

PROBE = Path(__file__).with_name("host_probe.mjs")
DECLARATION = {"scene": f"{uuid4()}@1", "trigger": "旧客户端报忙核对", "human_acceptance": {"required": False}}
CALLS = {"read": ("world_get_object", {"object_id": str(uuid4())}),
         "write": ("world_refresh_state", {"payload": {"title": "旧客户端报忙核对"}, "declaration": DECLARATION})}
SCENARIOS = {
    "lock": {"GOVERNED_LOCK_TIMEOUT_MS": "500", "GOVERNED_POOL_MAX_SIZE": "4", "GOVERNED_POOL_TIMEOUT_SECONDS": "5"},
    # 占着唯一池连接的那个请求要在栅栏上等满 8 秒，比下面所有调用加起来都久。
    "pool": {"GOVERNED_LOCK_TIMEOUT_MS": "8000", "GOVERNED_POOL_MAX_SIZE": "1", "GOVERNED_POOL_TIMEOUT_SECONDS": "2"},
}
# Retry-After 取刚超过的那个上限：lock 是等锁上限 0.5 秒进位成 1，pool 是等池上限 2 秒。
RETRY_AFTER = {"lock": 1, "pool": 2}


def git(*args: str) -> bytes:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, check=True).stdout


def checkout(ref: str, paths: list[str], destination: Path) -> Path:
    """把 ref 上的这些路径原样检出到 destination，不动工作区。"""
    with tarfile.open(fileobj=io.BytesIO(git("archive", ref, *paths))) as archive:
        archive.extractall(destination, filter="data")
    return destination


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def seed(args: argparse.Namespace) -> None:
    label = uuid4().hex[:12]
    with psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row) as conn:
        fixture = bootstrap.seed_scope(conn, f"runtime-acceptance-busy-clients-{label}",
                                       f"runtime-acceptance-busy-clients-company-{label}")
    with os.fdopen(os.open(args.state, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as stream:
        json.dump({"token": fixture["actors"]["ceo"]["token"]}, stream)
    print(json.dumps({"seeded_scope": fixture["scope_id"]}))


class Server:
    """一个真 API 进程（uvicorn）；源码目录和各项上限由调用方给。"""

    def __init__(self, source: Path, limits: dict[str, str]) -> None:
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.process = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "memory_service_app.main:app", "--host", "127.0.0.1",
             "--port", str(self.port), "--log-level", "warning"],
            env={**os.environ, **limits, "PYTHONPATH": str(source)}, cwd=source.parent,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def __enter__(self) -> "Server":
        for _ in range(150):
            try:
                if httpx.get(f"{self.url}/v1/health", timeout=2).status_code in (200, 503):
                    return self
            except httpx.HTTPError:
                time.sleep(0.2)
        self.__exit__()
        raise RuntimeError("server did not start")

    def __exit__(self, *exc: object) -> None:
        self.process.terminate()
        self.process.wait(10)


class Fence:
    """在本进程里用真正的治理事务占住这家公司的 scope 栅栏，直到退出。"""

    def __init__(self, token: str) -> None:
        self.held, self.release = threading.Event(), threading.Event()
        self.thread = threading.Thread(target=self.hold, args=(token,), daemon=True)

    def hold(self, token: str) -> None:
        with db.transaction(token):
            self.held.set()
            self.release.wait(30)

    def __enter__(self) -> "Fence":
        self.thread.start()
        assert self.held.wait(10), "could not take the scope fence"
        return self

    def __exit__(self, *exc: object) -> None:
        self.release.set()
        self.thread.join(10)


@contextmanager
def overload(kind: str, url: str, token: str):
    fence = Fence(token)
    holder = threading.Thread(target=lambda: httpx.get(
        f"{url}/v1/whoami", headers={"Authorization": f"Bearer {token}"}, timeout=30), daemon=True)
    with fence:
        if kind == "pool":
            holder.start()
            time.sleep(0.4)
        yield
    if holder.is_alive():
        holder.join(10)


def digest(text: str) -> dict:
    try:
        error = json.loads(text).get("error")
    except (ValueError, AttributeError):
        return {"unparsed": text[:80]}
    if not isinstance(error, dict):
        return {"no_error_object": True}
    return {"code": error.get("code"), "retry_after_seconds": error.get("retry_after_seconds"),
            "extra_fields": sorted(set(error) - {"code", "message", "retry_after_seconds"})}


async def mcp_session(src: Path, server: Server, token: str, log_dir: Path, kind: str) -> dict:
    """旧版本机 MCP 经 stdio：不忙时起（启动自检要过），过载里读一次、写一次，过载过去后再读一次。"""
    params = StdioServerParameters(command=sys.executable, args=["-m", "tkos_world_mcp.cli"], cwd=str(log_dir), env={
        "PYTHONPATH": str(src), "TKOS_WORLD_API_URL": server.url, "TKOS_WORLD_AGENT_TOKEN": token,
        "TKOS_WORLD_MCP_LOG_DIR": str(log_dir)})
    out: dict = {}
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        with overload(kind, server.url, token):
            for name, (tool, arguments) in CALLS.items():
                result = await session.call_tool(tool, arguments)
                out[name] = {"is_error": result.is_error, **digest(result.content[0].text)}
        result = await session.call_tool(*CALLS["read"])
        out["read_after_overload"] = {"is_error": result.is_error, **digest(result.content[0].text)}
    return out


def host_probe(directory: Path, server: Server, token: str) -> dict:
    run = subprocess.run(["node", str(PROBE), str(directory), server.url], input=token, capture_output=True,
                         text=True, timeout=60)
    return json.loads(run.stdout) if run.returncode == 0 else {"probe_failed": run.stderr[-200:]}


def run_scenario(kind: str, source: Path, token: str, mcp_src: Path, hosts: dict[str, Path], log_dir: Path) -> dict:
    with Server(source, SCENARIOS[kind]) as server:
        results = {"mcp": anyio.run(mcp_session, mcp_src, server, token, log_dir, kind)}
        for ref, directory in hosts.items():
            with overload(kind, server.url, token):
                results[f"host@{ref}"] = host_probe(directory, server, token)
        with overload(kind, server.url, token):
            reply = httpx.get(f"{server.url}/v1/whoami", headers={"Authorization": f"Bearer {token}"}, timeout=30)
            results["wire"] = {"status": reply.status_code, "retry_after_header": reply.headers.get("Retry-After"),
                               **digest(reply.text)}
    return results


def check(args: argparse.Namespace) -> None:
    token = json.loads(Path(args.state).read_text())["token"]
    baseline_ref = args.baseline_ref or git("merge-base", "HEAD", "main").decode().strip()
    with tempfile.TemporaryDirectory() as scratch_name:
        scratch = Path(scratch_name)
        baseline = checkout(baseline_ref, ["src"], scratch / "baseline") / "src"
        mcp_src = checkout(args.mcp_ref, ["src/tkos_world_mcp", "src/tkos_world_cli"], scratch / "mcp") / "src"
        hosts = {}
        for ref in args.host_ref:
            directory = checkout(ref, ["packages/world-capture", "packages/world-capture-host/connection.mjs"],
                                 scratch / f"host-{ref}")
            (directory / "node_modules/@tkos").mkdir(parents=True)
            (directory / "node_modules/@tkos/world-capture").symlink_to(directory / "packages/world-capture")
            hosts[ref] = directory
        report = {"baseline_ref": baseline_ref, "mcp_ref": args.mcp_ref, "host_refs": args.host_ref, "runs": {}}
        for name, source in (("baseline", baseline), ("current", ROOT / "src")):
            for kind in SCENARIOS:
                log_dir = scratch / f"mcp-log-{name}-{kind}"
                log_dir.mkdir()
                report["runs"][f"{name}/{kind}"] = run_scenario(kind, source, token, mcp_src, hosts, log_dir)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    sys.exit(1 if mismatches(report) else 0)


def mismatches(report: dict) -> list:
    """除了错误码与多出来的字段，别的都必须相同：基线答旧码、当前答新码，工具都报错，宿主都归为连接中断。"""
    found = []
    for kind in SCENARIOS:
        before, after = report["runs"][f"baseline/{kind}"], report["runs"][f"current/{kind}"]
        for call in ("read", "write"):
            old, new = before["mcp"][call], after["mcp"][call]
            if not (old["is_error"] and new["is_error"] and (old["code"], new["code"]) == ("EVIDENCE_UNAVAILABLE", "SERVICE_BUSY")
                    and old["retry_after_seconds"] is None and new["retry_after_seconds"] == RETRY_AFTER[kind]):
                found.append((kind, "mcp", call, old, new))
        if before["mcp"]["read_after_overload"] != after["mcp"]["read_after_overload"]:
            found.append((kind, "mcp", "read_after_overload", before["mcp"]["read_after_overload"], after["mcp"]["read_after_overload"]))
        old, new = before["wire"], after["wire"]
        if not ((old["status"], old["retry_after_header"], old["code"]) == (503, None, "EVIDENCE_UNAVAILABLE")
                and (new["status"], new["retry_after_header"], new["code"]) == (503, str(RETRY_AFTER[kind]), "SERVICE_BUSY")):
            found.append((kind, "wire", old, new))
        for client in (name for name in before if name.startswith("host@")):
            if before[client] != after[client] or before[client] != {"ok": False, "message": "connection_unavailable"}:
                found.append((kind, client, before[client], after[client]))
    for item in found:
        print("MISMATCH", item, file=sys.stderr)
    return found


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("seed").add_argument("--state", required=True)
    checking = sub.add_parser("check")
    checking.add_argument("--state", required=True)
    checking.add_argument("--baseline-ref", help="合并本改动之前的提交；默认 HEAD 与 main 的共同祖先")
    checking.add_argument("--mcp-ref", default="v0.10.0", help="旧本机 MCP 与命令行所在的 tag 或提交")
    checking.add_argument("--host-ref", action="append", default=None,
                          help="旧宿主连接模块所在的提交，可重复；默认 a75a0a4（0.1.0）与 82de9ac（0.1.3）")
    args = parser.parse_args()
    if args.command == "check" and not args.host_ref:
        args.host_ref = ["a75a0a4", "82de9ac"]
    {"seed": seed, "check": check}[args.command](args)


if __name__ == "__main__":
    main()
