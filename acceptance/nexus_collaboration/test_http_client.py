"""Actual Nexus clients against an isolated Runtime HTTP server; no provider or production call."""
import json
import os
from pathlib import Path
import socket
import subprocess
import threading
import time

import pytest
import uvicorn

from tests.test_task_writeback_db import world, seeded_world  # noqa: F401
from tests.test_world_service_source_recovery_db import _setup
from tests.test_world_source_services_db import _token


pytestmark = [pytest.mark.db, pytest.mark.owner]

# 根目录布局（PR #1）与 V15（runtime/feishu）把 WorldReader 放在不同位置，构造参数一致。
ROOT_WORLD_READER = "server/world.mjs"
V15_WORLD_READER = "packages/session/src/world.mjs"

# V15 的 WorldReader 只在问题匹配 /上(?:一场|一次|次|场)会|前一场会|之前.{0,6}(?:会议|会上)|前几场会|prior meeting|previous meeting/
# 时才调 POST /v1/world/company-context，否则逐类列对象清单；根目录布局在 includeContext 时总是调公司全局取材。
INVENTORY_QUESTION = "Synthetic Nexus correction scope and cross-person schema input dependencies"
PRIOR_MEETING_QUESTION = "上一场会定的 Synthetic Nexus correction scope and cross-person schema input dependencies 现在落到哪了？"


class MaterialGap(AssertionError):
    """取材缺项。xfail 只认它，写入侧或其他断言失败时 inventory 条仍照常变红。"""


def _world_reader_path(source: Path) -> str:
    for relative in (ROOT_WORLD_READER, V15_WORLD_READER):
        if (source / relative).is_file():
            return relative
    pytest.fail(f"{source} 下找不到 WorldReader：{ROOT_WORLD_READER} 与 {V15_WORLD_READER} 都不存在")


@pytest.fixture
def http_runtime():
    from memory_service_app.main import app

    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error", lifespan="off"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    try:
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.01)
        assert server.started
        yield port
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        listener.close()


@pytest.mark.parametrize("question, uses_company_context", [
    pytest.param(INVENTORY_QUESTION, False, id="inventory"),
    pytest.param(PRIOR_MEETING_QUESTION, True, id="company_context"),
])
def test_nexus_actual_http_round_trip_and_later_material_reuse(world, tmp_path, http_runtime, request, question, uses_company_context):
    source = os.environ.get("NEXUS_SOURCE_ROOT")
    if not source:
        pytest.skip("Set NEXUS_SOURCE_ROOT to the reviewed Nexus checkout for the cross-repository acceptance.")
    source = Path(source).resolve()
    assert (source / "after-meeting/world-source-return.mjs").is_file()
    world_reader = _world_reader_path(source)
    if world_reader == V15_WORLD_READER and not uses_company_context:
        request.applymarker(pytest.mark.xfail(strict=True, raises=MaterialGap, reason=(
            "V15 平常的问题不走公司全局取材，取不到写入的事实、跨人依赖和 Mission 负责人（A10）；"
            "Nexus 修好后本条会变红，届时去掉此标记")))
    w = world.w
    task, body = _setup(world, tmp_path)
    dependency = w.create("owner", "Task", "eo", {"title": "Synthetic cross-person schema input",
        "parent_ref": w.ref(world.made["M_est"])})["object_id"]
    w.act("owner", "world_assign", dependency, {"principal_id": world.pid["owner"]})
    w.act("owner", "world_relate", task, {"field": "depends_on", "refs": [w.ref(dependency)]})
    body["increment"]["items"][0]["target_ref"] = w.ref(task)
    request_file, token_file = tmp_path / "request.json", tmp_path / "service.token"
    request_file.write_text(json.dumps(body))
    token_file.write_text(_token(w, "agent"))
    request_file.chmod(0o600)
    token_file.chmod(0o600)
    port = http_runtime
    script = r"""
import {readFile} from 'node:fs/promises';
import {join} from 'node:path';
import {pathToFileURL} from 'node:url';
const p=process.env,root=p.NEXUS_TEST_ROOT;
const {AfterMeetingQueue}=await import(pathToFileURL(join(root,'after-meeting/queue.mjs')));
const {createWorldSourceReturn}=await import(pathToFileURL(join(root,'after-meeting/world-source-return.mjs')));
const {WorldReader}=await import(pathToFileURL(join(root,p.NEXUS_TEST_WORLD_READER)));
const body=JSON.parse(await readFile(p.NEXUS_TEST_REQUEST,'utf8'));
const binding=JSON.parse(p.NEXUS_TEST_BINDING),token=(await readFile(p.NEXUS_TEST_TOKEN,'utf8')).trim();
let posts=0,contextPosts=0,lose=true;
const transport=async(url,options)=>{
  const route=new URL(url),response=await fetch(p.NEXUS_TEST_BASE+route.pathname+route.search,options);
  if(options.method==='POST'&&route.pathname==='/v1/world/company-context')contextPosts++;
  if(options.method==='POST'&&route.pathname.endsWith('/sources/imports')){
posts++;if(lose&&response.ok){lose=false;await response.text();throw TypeError('Synthetic lost response after real HTTP commit');}
  }
  return response;
};
const file=p.NEXUS_TEST_QUEUE;
let queue=new AfterMeetingQueue(file);
const writer=()=>createWorldSourceReturn({queue,tokenFile:p.NEXUS_TEST_TOKEN,binding,sourceId:body.increment.source_id,transport});
const first=await writer().submit(body);queue.close();queue=new AfterMeetingQueue(file);
const recovered=await writer().submit(body),replayed=await writer().submit(body);
const reader=new WorldReader({token,transport,includeContext:true});
const materials=await reader.search(p.NEXUS_TEST_QUESTION);
const visible=JSON.stringify(materials);
console.log(JSON.stringify({first:first.status,recovered:recovered.status,replayed:replayed.status,posts,contextPosts,
  importId:recovered.importId,receiptId:recovered.result?.task_verification?.receipt?.receipt_id,
  hasFact:visible.includes('Synthetic initial report.'),hasDependency:visible.includes('Synthetic cross-person schema input'),
  hasOwner:visible.includes('Synthetic Mission Owner'),hasTaskPerson:visible.includes('Synthetic IC'),hasSourceTime:visible.includes(body.increment.items[0].occurred_at.slice(0,19))}));
queue.close();
"""
    environment = {"PATH": os.environ["PATH"], "NEXUS_TEST_ROOT": str(source),
        "NEXUS_TEST_REQUEST": str(request_file), "NEXUS_TEST_TOKEN": str(token_file),
        "NEXUS_TEST_BINDING": json.dumps({"scope_id": world.ids["scope_id"], "principal_id": world.pid["agent"]}),
        "NEXUS_TEST_BASE": f"http://127.0.0.1:{port}", "NEXUS_TEST_QUEUE": str(tmp_path / "queue.sqlite"),
        "NEXUS_TEST_WORLD_READER": world_reader, "NEXUS_TEST_QUESTION": question}
    ran = subprocess.run(["node", "--input-type=module", "-e", script], env=environment, capture_output=True, text=True, timeout=90)
    assert ran.returncode == 0, ran.stderr
    result = json.loads(ran.stdout.strip().splitlines()[-1])
    assert result["first"] == "needs_reconciliation"
    assert result["recovered"] == result["replayed"] == "completed" and result["posts"] == 2
    assert result["receiptId"]
    current = w.read(task)
    text = next(block["value"]["text"] for block in current["records"]["latest_state"]["blocks"] if block["id"] == "current_state")
    assert text.count("Synthetic initial report.") == 1
    events = w.clients["agent"].get(f"/v1/world/objects/{task}/events").json()["events"]
    assert sum(event["action"] == "world_refresh_state" for event in events) == 1
    if uses_company_context:
        assert result["contextPosts"] > 0, "问题没有走 POST /v1/world/company-context，这条用例没测到该接口"
    missing = [key for key in ("hasFact", "hasDependency", "hasOwner", "hasTaskPerson", "hasSourceTime") if not result[key]]
    if missing:
        raise MaterialGap(f"取材缺项 {missing}（company-context 调用 {result['contextPosts']} 次）")


def test_nexus_observes_the_real_personal_decision_after_a_process_restart(world, tmp_path, http_runtime):
    from tests.test_world_service_personal_operations_db import _propose, _prepare, _confirm

    source = os.environ.get("NEXUS_SOURCE_ROOT")
    if not source:
        pytest.skip("Set NEXUS_SOURCE_ROOT to the reviewed Nexus checkout for the cross-repository acceptance.")
    target, person, body, record = _propose(world, tmp_path)
    request_file, token_file = tmp_path / "request.json", tmp_path / "service.token"
    request_file.write_text(json.dumps(body))
    token_file.write_text(_token(world.w, "agent"))
    request_file.chmod(0o600)
    token_file.chmod(0o600)
    script = r"""
import {readFile} from 'node:fs/promises';
import {join} from 'node:path';
import {pathToFileURL} from 'node:url';
const p=process.env,root=p.NEXUS_TEST_ROOT;
const {AfterMeetingQueue}=await import(pathToFileURL(join(root,'after-meeting/queue.mjs')));
const {createWorldSourceReturn}=await import(pathToFileURL(join(root,'after-meeting/world-source-return.mjs')));
const body=JSON.parse(await readFile(p.NEXUS_TEST_REQUEST,'utf8'));
let posts=0;
const transport=async(url,options)=>{
  if(options.method==='POST')posts++;
  const route=new URL(url);return fetch(p.NEXUS_TEST_BASE+route.pathname+route.search,options);
};
const queue=new AfterMeetingQueue(p.NEXUS_TEST_QUEUE);
const writer=createWorldSourceReturn({queue,tokenFile:p.NEXUS_TEST_TOKEN,
  binding:JSON.parse(p.NEXUS_TEST_BINDING),sourceId:body.increment.source_id,transport});
const result=await writer.submit(body),decision=result.result?.decision_verification;
console.log(JSON.stringify({status:result.status,posts,recorded:decision?.recorded,
  receiptId:decision?.receipt?.receipt_id,actor:decision?.receipt?.actor_id,
  responsible:decision?.current_object?.business?.attributes?.responsible,
  hasPrivateConfirmation:JSON.stringify(result).includes('Confirm this precise world_assign proposal.')}));
queue.close();
"""
    environment = {"PATH": os.environ["PATH"], "NEXUS_TEST_ROOT": str(Path(source).resolve()),
        "NEXUS_TEST_REQUEST": str(request_file), "NEXUS_TEST_TOKEN": str(token_file),
        "NEXUS_TEST_BINDING": json.dumps({"scope_id": world.ids["scope_id"], "principal_id": world.pid["agent"]}),
        "NEXUS_TEST_BASE": f"http://127.0.0.1:{http_runtime}", "NEXUS_TEST_QUEUE": str(tmp_path / "decision.sqlite")}

    def run_client():
        ran = subprocess.run(["node", "--input-type=module", "-e", script], env=environment, capture_output=True, text=True, timeout=60)
        assert ran.returncode == 0, ran.stderr
        return json.loads(ran.stdout.strip().splitlines()[-1])

    first = run_client()
    assert first["status"] == "needs_person" and first["posts"] == 1
    _event, item = _prepare(world, person, record)
    confirmed = _confirm(world, person, item)
    done = world.w.clients[person].post(f"/v1/world-app/work-items/{item['item_id']}/submit", json={"expected_version": confirmed["version"]})
    assert done.status_code == 200, done.text
    observed = run_client()
    assert observed["status"] == "completed" and observed["posts"] == 0 and observed["recorded"] is True
    assert observed["receiptId"] == done.json()["item"]["result"]["receipt"]["receipt_id"]
    assert observed["actor"] == world.pid[person]
    assert observed["responsible"] == world.w.read(target)["business"]["attributes"]["responsible"] == world.pid["ic"]
    assert observed["hasPrivateConfirmation"] is False
