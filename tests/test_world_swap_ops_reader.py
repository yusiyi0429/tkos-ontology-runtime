"""换版套件读取用的凭证（D2，本人 11/19 定）：每个读取目录固定用只读 Agent ops-verify（「world 运维核对（读取）」），
reads.py、auth_probe.py、h7 第 5、5b 步都只认它，并用 whoami 核凭证文件里的确是它自己的只读凭证。目录里没有它、
没有凭证文件、文件是空的、它认证不了，或文件里是别的主体的、不是只读的凭证，就写明哪个目录、怎么补，不退回借用天枢或别的主体的凭证；换前（h6）换后（h7）都是它读，前后比对的口径不变。
起一个桩 API（本机端口；凭证 → 目录、主体键、scope），记下每个请求是谁发的，真跑 auth_probe.py、reads.py 和 h1、h6、h7
（docker 用假的）。不需要数据库。"""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import threading
import urllib.parse
import uuid

import pytest

from tests.test_world_swap_image_refs import FAKE_CURL, FAKE_DOCKER_FOR_H1, KIT, NEW_DEPLOY, kit, openapi, swap_host

OPENAPI_VERSION = "0.10.0"      # kit() 写进 kit.env 的那个，h7 第 5 步按它核
OBJECTS_PER_SCOPE = 3
PAGE = 2                        # 桩一页最多给两个，reads.py 要翻页
# a-agent 按字母排在 ops-verify 前面（h7 原来取字母序第一个 Agent）；tianshu 是 reads.py、auth_probe.py 原来优先取的
PRINCIPALS = {"a-agent": {"type": "agent"}, "ops-verify": {"type": "agent", "read_only": True},
              "someone": {"type": "human"}, "tianshu": {"type": "agent", "read_only": True}}
DIRS = ("out", "out-smoke")
ADD_FIX, ISSUE_FIX = "add-principals.sh", "issue-credential"


class Api:
    """桩 API。tokens：凭证 → (目录名, 主体键, scope_id, principal_id, 凭证级别 read|full)；whoami 照真接口答主体与凭证级别。revoked 里的凭证认得出是谁、但一律 401（过期或吊销了）；
    不认识的凭证也 401。log 记每个请求 (方法, 路径, 目录名, 主体键)，没带或不认识的凭证记 None。"""

    def __init__(self) -> None:
        self.tokens: dict[str, tuple[str, str, str, str, str]] = {}
        self.revoked: set[str] = set()
        self.objects: dict[str, list[str]] = {}
        self.log: list[tuple[str, str, str | None, str | None]] = []
        self.base, self.port = "", 0

    def requests(self, prefix: str) -> list[tuple[str | None, str | None]]:
        """路径以 prefix 开头的请求：(目录名, 主体键)，按到达顺序。"""
        return [(directory, key) for _, path, directory, key in self.log if path.startswith(prefix)]

    def callers(self, skip: str | tuple[str, ...]) -> set[str | None]:
        """除了路径以 skip 开头的，所有请求是谁发的。"""
        return {key for _, path, _, key in self.log if not path.startswith(skip)}


def handler(api: Api) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args) -> None:
            pass

        def reply(self, code: int, body: dict) -> None:
            data = json.dumps(body).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def serve(self, method: str) -> None:
            auth = self.headers.get("Authorization", "")
            token = auth[len("Bearer "):] if auth.startswith("Bearer ") else None
            who = api.tokens.get(token or "")
            api.log.append((method, self.path, who[0] if who else None, who[1] if who else None))
            if method == "POST":
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
            url = urllib.parse.urlsplit(self.path)
            if url.path == "/openapi.json":
                return self.reply(200, {"openapi": "3.1.0", "info": {"version": OPENAPI_VERSION}, "paths": {}})
            if who is None or token in api.revoked:
                return self.reply(401, {"error": {"code": "UNAUTHENTICATED"}})
            objects = api.objects[who[2]]
            parts = url.path.split("/")[1:]
            if method == "GET" and url.path == "/v1/whoami":
                return self.reply(200, {"principal": {"principal_id": who[3]},
                                        "credential": {"access_level": who[4], "last_used_at": None}})
            if method == "GET" and url.path == "/v1/world/objects":
                query = urllib.parse.parse_qs(url.query)
                start = int(query.get("cursor", ["0"])[0])
                end = start + min(int(query["limit"][0]), PAGE)
                items = [{"object_id": oid, "object_type": "Task", "contract_version": "tkos.world/0.3"}
                         for oid in objects[start:end]]
                return self.reply(200, {"items": items, "next_cursor": str(end) if end < len(objects) else None})
            if method == "GET" and parts[:3] == ["v1", "world", "objects"] and len(parts) in (4, 5) and parts[3] in objects:
                if len(parts) == 4:
                    return self.reply(200, {"object_id": parts[3]})
                if parts[4] == "events":
                    return self.reply(200, {"items": []})
            if method == "POST" and url.path == "/v1/world/company-context":
                return self.reply(200, {"interface_version": "tkos.world-company-context/0.1", "scope": {"scope_id": who[2]}})
            return self.reply(404, {"error": {"code": "NOT_FOUND"}})

        def do_GET(self) -> None:
            self.serve("GET")

        def do_POST(self) -> None:
            self.serve("POST")

    return Handler


@pytest.fixture
def api():
    stub = Api()
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler(stub))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    stub.port = server.server_address[1]
    stub.base = f"http://127.0.0.1:{stub.port}"
    yield stub
    server.shutdown()
    server.server_close()


def read_dir(api: Api, root: Path, name: str, ops: str = "ok") -> Path:
    """一个读取目录：ids.json 与各主体的凭证文件，凭证登记进桩。ops 是 ops-verify 的样子：ok；absent（ids.json 里没有）；
    no-file（有主体、没有凭证文件）；empty（凭证文件是空的）；revoked（凭证认证不了）；tianshu-token（ops-verify.token 里放的是
    天枢的凭证）；full（ops-verify 自己的凭证，但不是只读的）。别的主体的凭证都好好的。"""
    out = root / name
    out.mkdir(parents=True)
    scope = str(uuid.uuid4())
    principals = {key: {**value, "principal_id": str(uuid.uuid4())} for key, value in PRINCIPALS.items()
                  if not (key == "ops-verify" and ops == "absent")}
    (out / "ids.json").write_text(json.dumps({"scope_id": scope, "principals": principals}), encoding="utf-8")
    for key in principals:
        if key == "ops-verify" and ops == "no-file":
            continue
        token = secrets.token_urlsafe(16)
        level = "full" if key == "ops-verify" and ops == "full" else "read" if principals[key].get("read_only") else "full"
        api.tokens[token] = (name, key, scope, principals[key]["principal_id"], level)
        if key == "ops-verify" and ops == "revoked":
            api.revoked.add(token)
        path = out / f"{key}.token"
        path.write_text("" if key == "ops-verify" and ops == "empty" else token + "\n", encoding="utf-8")
        path.chmod(0o600)
    if ops == "tianshu-token":
        (out / "ops-verify.token").write_text((out / "tianshu.token").read_text(encoding="utf-8"), encoding="utf-8")
    api.objects[scope] = [str(uuid.uuid4()) for _ in range(OBJECTS_PER_SCOPE)]
    return out


def run(script: str, *args) -> subprocess.CompletedProcess:
    return subprocess.run(["python3", str(KIT / script), *map(str, args)], capture_output=True, text=True, check=False)


def summary_line(output: str, name: str) -> str:
    return next(line for line in output.splitlines() if line.startswith(f"{name}  scope="))


def point_kit_at(host: Path, app: Path, api: Api, lab: Path, **extra) -> None:
    """kit.env 加上读取目录（和 extra），.env 的本机 API 端口改成桩的。"""
    values = {"READ_ROOT": lab, "READ_DIRS": f'"{" ".join(DIRS)}"', **extra}
    with (host / "kit.env").open("a", encoding="utf-8") as stream:
        stream.write("".join(f"{key}={value}\n" for key, value in values.items()))
    env_file = app / ".env"
    env_file.write_text(env_file.read_text(encoding="utf-8").replace("RUNTIME_HTTP_PORT=8050", f"RUNTIME_HTTP_PORT={api.port}"),
                        encoding="utf-8")


def fake_bin(tmp_path: Path, **scripts: str) -> dict:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, script in scripts.items():
        (bin_dir / name).write_text(script, encoding="utf-8")
        (bin_dir / name).chmod(0o755)
    return {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "DOCKER_CALLS": str(tmp_path / "docker-calls")}


# ---- auth_probe.py 与 reads.py 选同一个主体 -------------------------------------------------------------------------

def test_auth_probe_and_reads_read_as_ops_verify_even_with_tianshu_there(tmp_path, api):
    lab, dest = tmp_path / "lab", tmp_path / "dest"
    dest.mkdir()
    for name in DIRS:
        read_dir(api, lab, name)
    probe = run("auth_probe.py", "record", api.base, lab, dest, "before", *DIRS)
    assert probe.returncode == 0, probe.stdout + probe.stderr
    for name in DIRS:
        assert summary_line(probe.stdout, name).endswith("读取用的 Agent 凭证：ops-verify"), probe.stdout
        assert json.loads((dest / f"before-auth-{name}.json").read_text(encoding="utf-8"))["reader"] == "ops-verify"
    # whoami 都是各主体用自己的凭证发的（逐个 whoami，加上核 ops-verify 身份的那一次）
    assert set(api.requests("/v1/whoami")) == {(name, key) for name in DIRS for key in PRINCIPALS}

    reads = run("reads.py", api.base, lab, dest, "before", *DIRS)
    assert reads.returncode == 0, reads.stdout + reads.stderr
    summaries = [json.loads(line) for line in reads.stdout.splitlines()]
    assert [(s["dir"], s["reader"], s["objects"], s["statuses"]) for s in summaries] == \
        [(name, "ops-verify", OBJECTS_PER_SCOPE, ["200/200"]) for name in DIRS]
    # 真读了每个对象和它的事件；除了逐个 whoami，所有请求都是 ops-verify 发的
    assert len(api.requests("/v1/world/objects/")) == 2 * OBJECTS_PER_SCOPE * len(DIRS)
    assert api.callers(skip="/v1/whoami") == {"ops-verify"}


@pytest.mark.parametrize(("ops", "fix"), [("absent", ADD_FIX), ("no-file", ADD_FIX), ("empty", ADD_FIX),
                                          ("revoked", ISSUE_FIX), ("tianshu-token", ISSUE_FIX), ("full", ISSUE_FIX)])
def test_no_usable_ops_verify_says_which_dir_and_how_and_borrows_nothing(tmp_path, api, ops, fix):
    lab, dest = tmp_path / "lab", tmp_path / "dest"
    dest.mkdir()
    broken = read_dir(api, lab, "out", ops)          # 同目录 tianshu、a-agent 的凭证都认证得了
    read_dir(api, lab, "out-smoke")
    probe = run("auth_probe.py", "record", api.base, lab, dest, "before", *DIRS)
    assert probe.returncode == 1, probe.stdout + probe.stderr
    lines = probe.stdout.splitlines()
    at = lines.index(summary_line(probe.stdout, "out"))
    assert lines[at].endswith("读取用的 Agent 凭证：没有"), probe.stdout
    assert str(broken) in lines[at + 1] and fix in lines[at + 1] and "不借用" in lines[at + 1], probe.stdout
    if ops in ("revoked", "tianshu-token", "full"):      # 签新的只读凭证；rotate-credential 只认当前有效的凭证
        assert "--read-only" in lines[at + 1], probe.stdout
    if ops == "revoked":
        assert "HTTP 401" in lines[at + 1], probe.stdout
    if ops == "empty":                                    # 控制面不覆盖已有文件，add-principals.sh 只跳过非空的
        assert "先删掉" in lines[at + 1], probe.stdout
    if ops == "tianshu-token":                            # 说明是主体不对，答出来的是天枢
        tianshu = json.loads((broken / "ids.json").read_text(encoding="utf-8"))["principals"]["tianshu"]["principal_id"]
        assert "主体" in lines[at + 1] and tianshu in lines[at + 1], probe.stdout
    if ops == "full":                                     # 说明是凭证级别不对
        assert "级别" in lines[at + 1] and "full" in lines[at + 1], probe.stdout
    assert json.loads((dest / "before-auth-out.json").read_text(encoding="utf-8"))["reader"] is None
    # 别的目录照旧核、照旧是 ops-verify
    assert summary_line(probe.stdout, "out-smoke").endswith("读取用的 Agent 凭证：ops-verify"), probe.stdout

    reads = run("reads.py", api.base, lab, dest, "before", *DIRS)
    assert reads.returncode != 0 and str(broken) in reads.stderr and fix in reads.stderr, reads.stdout + reads.stderr
    assert not (dest / "before-out.json").exists()
    # 不退回借用：谁的读取都没发出去（out 排第一个，reads.py 在它这里就停了）
    assert api.requests("/v1/world/objects") == []


# ---- h1 第 7 节 --------------------------------------------------------------------------------------------------

def h1_with_reads(tmp_path: Path, api: Api, lab: Path) -> list[str]:
    """真跑 h1（swap），读取目录在 lab、本机 API 端口指向桩，返回第 7 节起的输出。docker 一律失败：前几节照旧
    逐条报「不对」、h1 以 READONLY_CHECK_FAILED 结束，这里只看第 7 节。"""
    host = kit(tmp_path)
    for name in ("h1-readonly.sh", "auth_probe.py", "ops_reader.py", "scope-fingerprint.sql"):
        shutil.copy2(KIT / name, host / name)
    point_kit_at(host, tmp_path / "app", api, lab)
    env = fake_bin(tmp_path, curl=FAKE_CURL, docker=FAKE_DOCKER_FOR_H1)
    done = subprocess.run(["bash", str(host / "h1-readonly.sh")], capture_output=True, text=True, check=False,
                          env={**env, "LIVE_OPENAPI": openapi("0.11.1")})
    lines = done.stdout.splitlines()
    assert "## 7 读取目录的凭证各认证一次" in lines, done.stdout + done.stderr
    return lines[lines.index("## 7 读取目录的凭证各认证一次") + 1:]


def test_h1_flags_a_read_dir_without_ops_verify(tmp_path, api):
    lab = tmp_path / "lab"
    read_dir(api, lab, "out")
    broken = read_dir(api, lab, "out-smoke", "absent")
    section = h1_with_reads(tmp_path, api, lab)
    text = "\n".join(section)
    assert summary_line(text, "out").endswith("读取用的 Agent 凭证：ops-verify"), text
    assert summary_line(text, "out-smoke").endswith("读取用的 Agent 凭证：没有"), text
    assert any(str(broken) in line and ADD_FIX in line for line in section), text
    assert any(line.startswith("不对：") and "ops-verify" in line for line in section), text
    assert section[-1] == "READONLY_CHECK_FAILED"
    assert {key for directory, key in api.requests("/v1/world/objects") if directory == "out-smoke"} == set()


def test_h1_reads_as_ops_verify_in_every_dir(tmp_path, api):
    lab = tmp_path / "lab"
    for name in DIRS:
        read_dir(api, lab, name)
    section = h1_with_reads(tmp_path, api, lab)
    text = "\n".join(section)
    for name in DIRS:
        assert summary_line(text, name).endswith("读取用的 Agent 凭证：ops-verify"), text
    assert [line for line in section if line.startswith("不对：")] == [], text


# ---- h6 第 4 步：换前读取 ------------------------------------------------------------------------------------------

def h6_with_reads(tmp_path: Path, api: Api, ops: str) -> tuple[subprocess.CompletedProcess, Path, Path]:
    """真跑 h6（swap，预检通过）：第 4 步换前认证并读取打到桩上；再往下的 docker stop 假 docker 不认（退出 9）。"""
    host, app, env = swap_host(tmp_path, NEW_DEPLOY, preflight_ok=True)
    lab = tmp_path / "lab"
    broken = read_dir(api, lab, "out", ops)
    read_dir(api, lab, "out-smoke")
    point_kit_at(host, app, api, lab)
    done = subprocess.run(["bash", str(host / "h6-swap.sh")], capture_output=True, text=True, check=False, env=env)
    return done, host, broken


def test_h6_reads_before_the_swap_as_ops_verify(tmp_path, api):
    done, host, _ = h6_with_reads(tmp_path, api, "ok")
    assert done.returncode == 9 and "（阶段 stopped）" in done.stdout, done.stdout + done.stderr
    for name in DIRS:
        assert json.loads((host / f"before-auth-{name}.json").read_text(encoding="utf-8"))["reader"] == "ops-verify"
        assert json.loads((host / f"before-{name}.json").read_text(encoding="utf-8"))["reader"] == "ops-verify"
    assert len(api.requests("/v1/world/objects/")) == 2 * OBJECTS_PER_SCOPE * len(DIRS)
    assert api.callers(skip="/v1/whoami") == {"ops-verify"}


def test_h6_stops_before_stopping_services_when_a_read_dir_has_no_ops_verify(tmp_path, api):
    done, host, broken = h6_with_reads(tmp_path, api, "absent")
    assert done.returncode == 1 and "（阶段 env）" in done.stdout, done.stdout + done.stderr
    assert "停机开始" not in done.stdout
    assert any(str(broken) in line and ADD_FIX in line for line in done.stdout.splitlines()), done.stdout
    # reads.py 没跑：哪个主体都没读对象，发出去的只有 whoami
    assert api.requests("/v1/world/objects") == [] and not (host / "before-out.json").exists()
    assert api.callers(skip="/v1/whoami") == set()


def test_h6_requires_ops_reader_in_the_kit(tmp_path):
    host, _, env = swap_host(tmp_path, NEW_DEPLOY)
    (host / "ops_reader.py").unlink()
    done = subprocess.run(["bash", str(host / "h6-swap.sh")], capture_output=True, text=True, check=False, env=env)
    assert done.returncode == 2 and f"停下：缺 {host}/ops_reader.py" in done.stdout, done.stdout + done.stderr


def test_the_kit_ships_ops_reader():
    assert "ops_reader.py" in (KIT / "prepare-kit.sh").read_text(encoding="utf-8")


# ---- h7 第 3、5、5b 步：换后读取、whoami、公司全局取材 -----------------------------------------------------------------

def h7_with_reads(tmp_path: Path, api: Api, first_ops: str = "ok",
                  smoke_ops: str = "ok") -> tuple[subprocess.CompletedProcess, Path, Path, Path]:
    """真跑 h7（swap），读取目录 out、out-smoke，本机 API 端口指向桩。docker 一律失败（第 1、2、6 节照旧报 FAIL）。
    SRC 指向不存在的目录：第 4 步的 smoke.py --probe-only 跑不起来、不发请求（它逐个凭证探活，不在这次改动里）。"""
    host = kit(tmp_path)
    for name in ("h7-verify.sh", "reads.py", "ops_reader.py"):
        shutil.copy2(KIT / name, host / name)
    lab = tmp_path / "lab"
    first = read_dir(api, lab, "out", first_ops)
    smoke = read_dir(api, lab, "out-smoke", smoke_ops)
    point_kit_at(host, tmp_path / "app", api, lab, SRC=tmp_path / "no-src")
    env = fake_bin(tmp_path, docker=FAKE_DOCKER_FOR_H1)
    done = subprocess.run(["bash", str(host / "h7-verify.sh")], capture_output=True, text=True, check=False, env=env)
    return done, host, first, smoke


def step_json(output: str, header: str) -> dict:
    lines = output.splitlines()
    at = next(i for i, line in enumerate(lines) if line.startswith(header))
    return json.loads(lines[at + 1])


def test_h7_whoami_company_context_and_reads_are_all_ops_verify(tmp_path, api):
    done, host, _, _ = h7_with_reads(tmp_path, api)
    assert "== 5b " in done.stdout, done.stdout + done.stderr
    whoami, company = step_json(done.stdout, "== 5 "), step_json(done.stdout, "== 5b ")
    assert (whoami["ok"], whoami.get("reader"), whoami["whoami"]) == (True, "ops-verify", 200), done.stdout
    assert (company["ok"], company.get("reader"), company["scope_matches_smoke"]) == (True, "ops-verify", True), done.stdout
    assert ("out", "ops-verify") in api.requests("/v1/whoami")                       # 第 5 步：第一个读取目录的
    assert api.requests("/v1/world/company-context") == [("out-smoke", "ops-verify")] * 3
    for name in DIRS:
        assert json.loads((host / f"after-{name}.json").read_text(encoding="utf-8"))["reader"] == "ops-verify"
    # 换后读取、whoami、取材，带凭证的请求全是 ops-verify 的（不带凭证的只有 openapi）
    assert api.callers(skip="/openapi.json") == {"ops-verify"}


@pytest.mark.parametrize(("ops", "fix"), [("absent", ADD_FIX), ("tianshu-token", ISSUE_FIX)])
def test_h7_whoami_borrows_nothing_when_the_first_read_dir_has_no_usable_ops_verify(tmp_path, api, ops, fix):
    done, _, first, _ = h7_with_reads(tmp_path, api, first_ops=ops)
    assert "== 5b " in done.stdout, done.stdout + done.stderr
    whoami = step_json(done.stdout, "== 5 ")
    assert whoami["ok"] is False and str(first) in whoami["reason"] and fix in whoami["reason"], done.stdout
    assert "whoami" not in whoami, done.stdout
    # out 里谁都没读：没有它就一个请求都不发；文件里是天枢的，只有核身份的 whoami 带着它发出去
    assert {key for directory, key in api.requests("/v1/whoami") if directory == "out"} == \
        (set() if ops == "absent" else {"tianshu"})
    assert [r for r in api.log if r[2] == "out" and r[1] != "/v1/whoami"] == []
    assert api.callers(skip=("/openapi.json", "/v1/whoami")) == {"ops-verify"}
    assert done.stdout.splitlines()[-1] == "VERIFY_FAILED"


@pytest.mark.parametrize(("ops", "fix"), [("absent", ADD_FIX), ("tianshu-token", ISSUE_FIX)])
def test_h7_company_context_borrows_nothing_when_the_smoke_scope_has_no_usable_ops_verify(tmp_path, api, ops, fix):
    done, _, _, smoke = h7_with_reads(tmp_path, api, smoke_ops=ops)
    assert "== 5b " in done.stdout, done.stdout + done.stderr
    company = step_json(done.stdout, "== 5b ")
    assert company["ok"] is False and str(smoke) in company["reason"] and fix in company["reason"], done.stdout
    assert api.requests("/v1/world/company-context") == []
    assert api.callers(skip=("/openapi.json", "/v1/whoami")) == {"ops-verify"}
    assert done.stdout.splitlines()[-1] == "VERIFY_FAILED"
