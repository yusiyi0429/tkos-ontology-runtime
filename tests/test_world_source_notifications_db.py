"""Official Feishu is the only fake; notification state uses HTTP and app-role PG."""
from datetime import datetime, timedelta, timezone
import json
import os
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
import pytest

from tests.test_task_writeback_db import world, seeded_world  # noqa: F401
from tests.test_world_app_sources_db import _select
from tests.test_world_source_runs_db import _report


pytestmark = [pytest.mark.db, pytest.mark.owner]
PREFIX = "/v1/world-app/source-notifications"


@pytest.fixture
def provider(world,monkeypatch):
    from memory_service_runtime.governed import feishu_source_notifications as adapter

    class Provider:
        def __init__(self):
            self.codes=set()
            self.messages={}
            self.attempts=[]
            self.posts=0
            self.puts=0
            self.fail_send=None
            self.tenant="synthetic-tenant"
            self.open_id="ou_synthetic_person"

        def handle(self,request):
            assert request.url.host in {"accounts.feishu.cn","open.feishu.cn"}
            if request.url.path=="/oauth/v3/token":
                data=parse_qs(request.content.decode())
                assert data.get("client_id")==["cli_synthetic_notifications"]
                assert data.get("client_secret")==["synthetic-app-secret-not-real"]
                assert "application/x-www-form-urlencoded" in request.headers["content-type"]
                if data["grant_type"]==["authorization_code"]:
                    code=data["code"][0]
                    if code in self.codes or code=="synthetic-invalid-code":
                        return httpx.Response(400,json={"code":20029,"error":"invalid_grant"})
                    self.codes.add(code)
                    return httpx.Response(200,json={"code":0,"access_token":"synthetic-user-token-not-real","refresh_token":"synthetic-refresh-not-to-store","expires_in":3600})
                assert data["grant_type"]==["client_credentials"]
                return httpx.Response(200,json={"code":0,"access_token":"synthetic-tenant-token-not-real","expires_in":7200})
            if request.url.path=="/open-apis/authen/v1/user_info":
                assert request.headers["authorization"]=="Bearer synthetic-user-token-not-real"
                return httpx.Response(200,json={"code":0,"data":{"open_id":self.open_id,"tenant_key":self.tenant,
                    "name":"Never inferred or backfilled into World","email":"discard@example.invalid"}})
            assert request.headers["authorization"]=="Bearer synthetic-tenant-token-not-real"
            body=json.loads(request.content)
            if request.method=="POST" and request.url.path=="/open-apis/im/v1/messages":
                self.posts+=1
                self.attempts.append(body)
                assert request.url.params["receive_id_type"]=="open_id"
                assert body["receive_id"]==self.open_id and body["msg_type"]=="text"
                if self.fail_send=="rate_limit":
                    self.fail_send=None
                    return httpx.Response(429,json={"code":99991400,"msg":"do not persist provider error text"})
                identifier=f"om_synthetic_{len(self.messages)+1}"
                self.messages[identifier]=body
                if self.fail_send=="lost_reply":
                    self.fail_send=None
                    raise httpx.ReadTimeout("synthetic provider reply lost",request=request)
                if self.fail_send=="boundary_exit":
                    self.fail_send=None
                    raise SystemExit("synthetic notification boundary exit")
                return httpx.Response(200,json={"code":0,"data":{"message_id":identifier}})
            if request.method=="PUT" and request.url.path.startswith("/open-apis/im/v1/messages/"):
                self.puts+=1
                identifier=request.url.path.rsplit("/",1)[1]
                assert identifier in self.messages
                assert self.messages[identifier]["receive_id"]==self.open_id
                self.messages[identifier]["content"]=body["content"]
                return httpx.Response(200,json={"code":0})
            raise AssertionError("Only the finite official Feishu endpoints are allowed.")

    fake=Provider()
    for key,value in {"APP_ID":"cli_synthetic_notifications","APP_SECRET":"synthetic-app-secret-not-real",
                      "SCOPE_ID":world.ids["scope_id"],"TENANT_KEY":"synthetic-tenant"}.items():
        monkeypatch.setenv(f"TKOS_SOURCE_FEISHU_{key}",value)
    monkeypatch.delenv("TKOS_SOURCE_FEISHU_APP_SECRET_FILE",raising=False)
    monkeypatch.setenv("TKOS_WORLD_PUBLIC_URL","https://world.example.invalid")
    monkeypatch.setattr(adapter,"HTTP",lambda **kwargs:httpx.Client(transport=httpx.MockTransport(fake.handle),**kwargs))
    return fake


def _bind(api,*,open_id="ou_synthetic_person"):
    previous=api.get(f"{PREFIX}/connection").json()["binding"]
    started=api.post(f"{PREFIX}/bindings/prepare",json={})
    assert started.status_code==200, f"HTTP {started.status_code}"
    data=started.json()
    query=parse_qs(urlsplit(data["authorization_url"]).query)
    assert query["client_id"]==["cli_synthetic_notifications"]
    assert "offline_access" not in query["scope"][0]
    callback=api.get(f"{PREFIX}/oauth/callback",params={"state":query["state"][0],"code":f"synthetic-code-{data['challenge_id']}"})
    assert callback.status_code==200, f"HTTP {callback.status_code}"
    assert api.get(f"{PREFIX}/connection").json()["binding"]==previous
    proof=api.get(f"{PREFIX}/bindings/challenges/{data['challenge_id']}")
    assert proof.status_code==200 and proof.json()["status"]=="verified"
    request=proof.json()["request"]
    assert request["open_id"]==open_id
    submission={"request":request,"confirmation":{
        "mode":"current_dialogue","decision":"confirm","approved_digest":request["digest"],
        "text":"Confirm this verified personal Feishu destination for source issue reminders.","confirmed_at":datetime.now(timezone.utc).isoformat()}}
    confirmed=api.post(f"{PREFIX}/bindings",json=submission)
    assert confirmed.status_code==200, f"HTTP {confirmed.status_code}"
    data["submission"]=submission
    return confirmed.json()["binding"],data


def _step_worker(world,api,selection_id):
    from memory_service_runtime.config import RuntimeConfig
    from memory_service_runtime.worker import RuntimeWorker
    from memory_service_runtime.governed.world_source_notification_worker import dispatch
    from memory_service_runtime.governed.world_app_source_notifications import TASK

    scope=api.get("/v1/whoami").json()["scope"]
    worker=RuntimeWorker(RuntimeConfig(database_url=os.environ["APP_DATABASE_URL"],tenant_id=scope["tenant_id"],
        organization_id=scope["company_id"],worker_id="synthetic-notification-worker",retry_base_seconds=1,retry_max_seconds=1,
        claim_scopes=frozenset({(scope["tenant_id"],scope["company_id"])})),handlers={TASK:dispatch})
    before=api.get(f"{PREFIX}/selections/{selection_id}").json()["watch"]["version"]
    for _ in range(200):
        if not worker.run_once():
            break
        row=api.get(f"{PREFIX}/selections/{selection_id}").json()["watch"]
        if row["version"]>before:
            return row
    current=api.get(f"{PREFIX}/selections/{selection_id}").json()
    pytest.fail(f"The real notification worker did not process its watch: {current['queue']}",pytrace=False)


def _enable(api,selection):
    response=api.post(f"{PREFIX}/selections/{selection['selection_id']}/enable",json={"selection_version":selection["version"]})
    assert response.status_code==200, f"HTTP {response.status_code}"
    return response.json()["watch"]


def _wake(api,selection_id):
    watch=api.get(f"{PREFIX}/selections/{selection_id}").json()["watch"]
    response=api.post(f"{PREFIX}/selections/{selection_id}/evaluate",json={"expected_version":watch["version"]})
    assert response.status_code==200, f"HTTP {response.status_code}"


def _failure(api,selection_id,minutes_ago):
    at=(datetime.now(timezone.utc)-timedelta(minutes=minutes_ago)).isoformat()
    response=api.post(f"/v1/world-app/sources/{selection_id}/runs",json=_report(observed_at=at,started_at=at,finished_at=at,
        coverage_status="unavailable",coverage_code="selected_location_unavailable",delivery_status="blocked"))
    assert response.status_code==200, f"HTTP {response.status_code}"
    return response.json()["run"]


def _reserved_task(api,watch):
    from memory_service_runtime.governed import db
    from memory_service_runtime.repository import get_task
    with db.transaction(api.headers["authorization"].removeprefix("Bearer ")) as (conn,ctx):
        row=conn.execute("SELECT task_id FROM gov_world_source_notice_watches WHERE scope_id=%s AND principal_id=%s AND watch_id=%s AND version=%s",
            (ctx.scope_id,ctx.principal_id,watch["watch_id"],watch["version"])).fetchone()
        return get_task(conn,str(row["task_id"]),tenant_id=ctx.tenant_id,organization_id=ctx.company_id)


def test_notifications_are_honestly_unconfigured_and_cannot_self_assert_a_recipient(world, monkeypatch):
    for key in ("APP_ID", "APP_SECRET", "APP_SECRET_FILE", "SCOPE_ID", "TENANT_KEY"):
        monkeypatch.delenv(f"TKOS_SOURCE_FEISHU_{key}", raising=False)
    api = world.w.clients["ic"]
    response = api.get(f"{PREFIX}/connection")
    assert response.status_code == 200, f"HTTP {response.status_code}"
    assert response.json()["status"] == "not_configured"
    assert response.json()["provider"] == "feishu"
    assert response.json()["binding"] is None
    begin = api.post(f"{PREFIX}/bindings/prepare", json={})
    assert begin.status_code == 503
    assert begin.json()["error"]["code"] == "FEISHU_NOT_CONFIGURED"
    spoofed = api.post(f"{PREFIX}/bindings", json={"open_id": "ou_synthetic_unverified", "verified": True})
    assert spoofed.status_code == 422


def test_official_login_proof_is_bound_to_current_person_and_does_not_send_a_message(world,provider):
    api=world.w.clients["ic"]
    bound,started=_bind(api)
    assert bound["status"]=="active" and provider.posts==0
    assert api.get(f"{PREFIX}/connection").json()["status"]=="identity_verified"
    assert world.w.clients["owner"].get(f"{PREFIX}/bindings/challenges/{started['challenge_id']}").status_code==404
    state=parse_qs(urlsplit(started["authorization_url"]).query)["state"][0]
    assert api.get(f"{PREFIX}/oauth/callback",params={"state":state,"code":"synthetic-other-code"}).status_code==403
    assert api.post(f"{PREFIX}/bindings",json=started["submission"]).json()["binding"]["version"]==bound["version"]
    altered=json.loads(json.dumps(started["submission"]))
    altered["confirmation"]["text"]="A different decision cannot replace the saved original."
    assert api.post(f"{PREFIX}/bindings",json=altered).status_code==409


def test_real_source_runs_are_quiet_then_merge_one_persistent_problem_and_update_it_on_recovery(world,provider):
    api,task=world.w.clients["ic"],world.made["T_prog"]
    _bind(api)
    quiet=_select(api,task,source={"adapter":"work-increment/0.1","source_id":f"notification-quiet:{uuid4()}","locator":"local-source:synthetic-quiet"})
    assert api.post(f"/v1/world-app/sources/{quiet['selection_id']}/runs",json=_report()).status_code==200
    _enable(api,quiet)
    healthy=_step_worker(world,api,quiet["selection_id"])
    assert healthy["state"]["phase"]=="idle" and provider.posts==0
    selected=_select(api,task,source={"adapter":"work-increment/0.1","source_id":f"notification-failure:{uuid4()}","locator":"local-source:synthetic-failure"})
    identifier=selected["selection_id"]
    first=_failure(api,identifier,20)
    _failure(api,identifier,0)
    _enable(api,selected)
    failed=_step_worker(world,api,identifier)
    assert failed["state"]["phase"]=="open" and failed["state"]["delivery_state"]=="delivered"
    assert provider.posts==1 and provider.puts==0
    assert datetime.fromisoformat(failed["state"]["problem_since"])==datetime.fromisoformat(first["observed_at"])
    _failure(api,identifier,0)
    _wake(api,identifier)
    merged=_step_worker(world,api,identifier)
    assert merged["state"]["issue_id"]==failed["state"]["issue_id"]
    assert merged["state"]["problem_since"]==failed["state"]["problem_since"] and provider.posts==1
    assert api.post(f"/v1/world-app/sources/{identifier}/runs",json=_report()).status_code==200
    _wake(api,identifier)
    restored=_step_worker(world,api,identifier)
    assert restored["state"]["phase"]=="recovered" and restored["state"]["message_id"]==failed["state"]["message_id"]
    assert provider.posts==1 and provider.puts==1
    text=json.loads(provider.messages[restored["state"]["message_id"]]["content"])["text"]
    assert "恢复更新" in text and "不确认 Task 正式完成" in text


def test_unknown_original_send_is_visible_and_does_not_resend_even_after_disable_enable(world,provider):
    api=world.w.clients["ic"]
    _bind(api)
    selected=_select(api,world.made["T_prog"])
    identifier=selected["selection_id"]
    _failure(api,identifier,20)
    _failure(api,identifier,0)
    _enable(api,selected)
    provider.fail_send="lost_reply"
    unknown=_step_worker(world,api,identifier)
    assert unknown["state"]["delivery_state"]=="delivery_unknown"
    assert provider.posts==1 and len(provider.messages)==1
    retry=api.post(f"{PREFIX}/selections/{identifier}/retry",json={"expected_version":unknown["version"]})
    assert retry.status_code==409 and retry.json()["error"]["code"]=="NOTIFICATION_DELIVERY_UNKNOWN"
    assert api.post(f"{PREFIX}/selections/{identifier}/disable",json={"expected_version":unknown["version"]}).status_code==200
    _enable(api,selected)
    still_unknown=_step_worker(world,api,identifier)
    assert still_unknown["state"]["delivery_state"]=="delivery_unknown" and provider.posts==1
    assert still_unknown["state"]["send_key"]==unknown["state"]["send_key"]
    assert still_unknown["state"]["problem_since"]==unknown["state"]["problem_since"]
    assert api.post(f"/v1/world-app/sources/{identifier}/runs",json=_report()).status_code==200
    _wake(api,identifier)
    restored=_step_worker(world,api,identifier)
    assert restored["state"]["phase"]=="recovered" and restored["state"]["delivery_state"]=="delivery_unknown"
    assert provider.posts==1 and provider.puts==0


@pytest.mark.parametrize("lost_reply",[True,False])
def test_real_worker_preserves_unknown_delivery_through_authority_loss_and_verified_reconnection(world,provider,lost_reply):
    api=world.w.clients["ic"]
    bound,_=_bind(api)
    selected=_select(api,world.made["T_prog"])
    identifier=selected["selection_id"]
    _failure(api,identifier,20)
    _failure(api,identifier,0)
    _enable(api,selected)
    provider.fail_send="lost_reply" if lost_reply else None
    original=_step_worker(world,api,identifier)
    assert provider.posts==1 and len(provider.messages)==1
    # Queue a real immediately due task while the binding is current. The real
    # worker must process that lease after revocation, rather than skip this gap.
    _wake(api,identifier)
    assert api.post(f"{PREFIX}/bindings/revoke",json={"expected_version":bound["version"]}).status_code==200
    stopped=_step_worker(world,api,identifier)
    assert stopped["state"]["phase"]=="suppressed"
    if lost_reply:
        assert stopped["state"]["delivery_state"]=="delivery_unknown"
    assert provider.posts==1 and provider.puts==0
    _bind(api)
    _enable(api,selected)
    resumed=_step_worker(world,api,identifier)
    assert resumed["state"]["send_key"]==original["state"]["send_key"]
    assert provider.posts==1
    if lost_reply:
        assert resumed["state"]["delivery_state"]=="delivery_unknown"
        refused=api.post(f"{PREFIX}/selections/{identifier}/retry",json={"expected_version":resumed["version"]})
        assert refused.status_code==409
    assert api.post(f"/v1/world-app/sources/{identifier}/runs",json=_report()).status_code==200
    _wake(api,identifier)
    recovered=_step_worker(world,api,identifier)
    assert recovered["state"]["phase"]=="recovered" and provider.posts==1
    if lost_reply:
        assert recovered["state"]["delivery_state"]=="delivery_unknown" and provider.puts==0
    else:
        assert recovered["state"]["message_id"]==original["state"]["message_id"] and provider.puts==1


def test_disable_cannot_erase_an_uncertain_create_left_by_a_real_worker_boundary_exit(world,provider):
    api=world.w.clients["ic"]
    _bind(api)
    selected=_select(api,world.made["T_prog"])
    identifier=selected["selection_id"]
    _failure(api,identifier,20)
    _failure(api,identifier,0)
    _enable(api,selected)
    provider.fail_send="boundary_exit"
    # The only injection is the external HTTP boundary. Core intent and lease
    # really persist; the message outcome transaction really rolls back.
    with pytest.raises(SystemExit,match="synthetic notification boundary exit"):
        _step_worker(world,api,identifier)
    original=api.get(f"{PREFIX}/selections/{identifier}").json()["watch"]
    assert original["state"]["delivery_state"]=="sending" and original["state"]["message_id"] is None
    assert _reserved_task(api,original).state=="in_progress"
    assert api.post(f"{PREFIX}/selections/{identifier}/disable",json={"expected_version":original["version"]}).status_code==200
    disabled=api.get(f"{PREFIX}/selections/{identifier}").json()["watch"]
    assert disabled["state"]["phase"]=="suppressed" and disabled["state"]["delivery_state"]=="delivery_unknown"
    _enable(api,selected)
    resumed=_step_worker(world,api,identifier)
    assert resumed["state"]["delivery_state"]=="delivery_unknown"
    assert resumed["state"]["send_key"]==original["state"]["send_key"] and provider.posts==1


@pytest.mark.parametrize("send_to_b",[False,True])
def test_unknown_destination_a_survives_verified_account_cycles_even_when_b_has_its_own_notice(world,provider,send_to_b):
    api=world.w.clients["ic"]
    a_binding,_=_bind(api)
    selected=_select(api,world.made["T_prog"])
    identifier=selected["selection_id"]
    _failure(api,identifier,20)
    _failure(api,identifier,0)
    _enable(api,selected)
    provider.fail_send="lost_reply"
    a=_step_worker(world,api,identifier)
    assert a["state"]["delivery_state"]=="delivery_unknown"
    provider.open_id="ou_synthetic_second_account"
    _bind(api,open_id=provider.open_id)
    _enable(api,selected)
    b=_step_worker(world,api,identifier) if send_to_b else None
    if b:
        assert b["state"]["message_id"] and provider.posts==2
    provider.open_id="ou_synthetic_person"
    current,_=_bind(api)
    restored=_enable(api,selected)
    assert restored["binding_version"]==current["version"] and current["version"]!=a_binding["version"]
    for field in ("issue_id","send_key","problem_since","phase","delivery_state"):
        assert restored["state"][field]==a["state"][field]
    same=_step_worker(world,api,identifier)
    assert same["state"]["delivery_state"]=="delivery_unknown"
    assert same["state"]["send_key"]==a["state"]["send_key"] and same["state"]["problem_since"]==a["state"]["problem_since"]
    assert provider.posts==1+int(send_to_b) and provider.puts==0
    assert sum(message["receive_id"]=="ou_synthetic_person" for message in provider.messages.values())==1
    if b:
        assert api.post(f"/v1/world-app/sources/{identifier}/runs",json=_report()).status_code==200
        _wake(api,identifier)
        a_recovery=_step_worker(world,api,identifier)
        assert a_recovery["state"]["delivery_state"]=="delivery_unknown" and provider.puts==0
        provider.open_id="ou_synthetic_second_account"
        _bind(api,open_id=provider.open_id)
        restored_b=_enable(api,selected)
        assert restored_b["state"]["message_id"]==b["state"]["message_id"]
        b_recovery=_step_worker(world,api,identifier)
        assert b_recovery["state"]["sent_phase"]=="recovered" and provider.posts==2 and provider.puts==1
        provider.open_id="ou_synthetic_person"
        _bind(api)
        _enable(api,selected)
        still_unknown=_step_worker(world,api,identifier)
        assert still_unknown["state"]["delivery_state"]=="delivery_unknown" and provider.posts==2
        assert still_unknown["state"]["send_key"]==a["state"]["send_key"]


def test_known_recipient_histories_update_their_own_message_and_a_real_new_episode_can_notify(world,provider):
    api=world.w.clients["ic"]
    _bind(api)
    selected=_select(api,world.made["T_prog"])
    identifier=selected["selection_id"]
    _failure(api,identifier,20)
    _failure(api,identifier,0)
    _enable(api,selected)
    a=_step_worker(world,api,identifier)
    provider.open_id="ou_synthetic_second_account"
    _bind(api,open_id=provider.open_id)
    _enable(api,selected)
    b=_step_worker(world,api,identifier)
    assert provider.posts==2 and a["state"]["message_id"]!=b["state"]["message_id"]
    provider.open_id="ou_synthetic_person"
    _bind(api)
    restored_a=_enable(api,selected)
    assert restored_a["state"]["message_id"]==a["state"]["message_id"]
    assert restored_a["state"]["problem_since"]==a["state"]["problem_since"]
    _step_worker(world,api,identifier)
    assert provider.posts==2 and provider.puts==0
    assert api.post(f"/v1/world-app/sources/{identifier}/runs",json=_report()).status_code==200
    _wake(api,identifier)
    a_recovery=_step_worker(world,api,identifier)
    assert a_recovery["state"]["message_id"]==a["state"]["message_id"] and provider.puts==1
    provider.open_id="ou_synthetic_second_account"
    _bind(api,open_id=provider.open_id)
    restored_b=_enable(api,selected)
    assert restored_b["state"]["message_id"]==b["state"]["message_id"]
    b_recovery=_step_worker(world,api,identifier)
    assert b_recovery["state"]["sent_phase"]=="recovered" and provider.posts==2 and provider.puts==2
    assert api.post(f"/v1/world-app/sources/{identifier}/runs",json=_report(pending_count=1,
        pending=[{"item_id":"synthetic-new-personal-problem","reason":"target_unknown"}])).status_code==200
    _wake(api,identifier)
    new_problem=_step_worker(world,api,identifier)
    assert new_problem["state"]["issue_id"]!=b["state"]["issue_id"]
    assert new_problem["state"]["send_key"]!=b["state"]["send_key"]
    assert provider.posts==3 and provider.puts==2


def test_explicit_rate_rejection_can_retry_the_original_key_and_text_without_resetting_problem_time(world,provider):
    api=world.w.clients["ic"]
    _bind(api)
    selected=_select(api,world.made["T_prog"])
    identifier=selected["selection_id"]
    _failure(api,identifier,20)
    _failure(api,identifier,0)
    _enable(api,selected)
    provider.fail_send="rate_limit"
    rejected=_step_worker(world,api,identifier)
    assert rejected["state"]["delivery_state"]=="retryable" and provider.posts==1 and len(provider.messages)==0
    _failure(api,identifier,0)
    response=api.post(f"{PREFIX}/selections/{identifier}/retry",json={"expected_version":rejected["version"]})
    assert response.status_code==200
    accepted=_step_worker(world,api,identifier)
    assert accepted["state"]["delivery_state"]=="delivered" and provider.posts==2 and len(provider.messages)==1
    assert provider.attempts[0]==provider.attempts[1]
    assert accepted["state"]["problem_since"]==rejected["state"]["problem_since"]


def test_revoked_personal_binding_stops_an_already_queued_notice(world,provider):
    api=world.w.clients["ic"]
    bound,_=_bind(api)
    selected=_select(api,world.made["T_prog"])
    identifier=selected["selection_id"]
    _failure(api,identifier,20)
    _failure(api,identifier,0)
    _enable(api,selected)
    assert api.post(f"{PREFIX}/bindings/revoke",json={"expected_version":bound["version"]}).status_code==200
    stopped=_step_worker(world,api,identifier)
    assert stopped["state"]["phase"]=="suppressed" and stopped["state"]["delivery_state"]=="blocked"
    assert provider.posts==0


def test_transient_failure_is_quiet_and_concrete_personal_pending_is_immediate(world,provider):
    api=world.w.clients["ic"]
    _bind(api)
    selected=_select(api,world.made["T_prog"])
    identifier=selected["selection_id"]
    _failure(api,identifier,0)
    _enable(api,selected)
    transient=_step_worker(world,api,identifier)
    assert transient["state"]["phase"]=="idle" and provider.posts==0
    response=api.post(f"/v1/world-app/sources/{identifier}/runs",json=_report(pending_count=1,
        pending=[{"item_id":"synthetic-unsynced-draft","reason":"target_unknown"}]))
    assert response.status_code==200
    _wake(api,identifier)
    necessary=_step_worker(world,api,identifier)
    assert necessary["state"]["kind"]=="needs_person" and necessary["state"]["delivery_state"]=="delivered"
    assert provider.posts==1
    text=json.loads(provider.messages[necessary["state"]["message_id"]]["content"])["text"]
    assert "本人动作" in text and "有权人" in text


def test_replaced_queued_watch_task_is_a_real_stale_noop(world,provider):
    api=world.w.clients["ic"]
    _bind(api)
    selected=_select(api,world.made["T_prog"])
    identifier=selected["selection_id"]
    assert api.post(f"/v1/world-app/sources/{identifier}/runs",json=_report()).status_code==200
    initial=_enable(api,selected)
    original=_reserved_task(api,initial)
    _wake(api,identifier)
    replacement=api.get(f"{PREFIX}/selections/{identifier}").json()["watch"]
    assert _reserved_task(api,replacement).task_id!=original.task_id
    _step_worker(world,api,identifier)
    completed=_reserved_task(api,initial)
    assert completed.state=="succeeded" and completed.result["status"]=="stale_claim"
    assert provider.posts==0


def test_in_progress_watch_check_is_not_recreated_by_an_evaluate_request(world,provider):
    import psycopg
    from memory_service_runtime.governed import db
    from memory_service_runtime.repository import claim_task, succeed_task
    from memory_service_runtime.governed.world_source_notification_worker import dispatch
    from memory_service_runtime.governed.world_app_source_notifications import TASK

    api=world.w.clients["ic"]
    _bind(api)
    selected=_select(api,world.made["T_prog"])
    identifier=selected["selection_id"]
    assert api.post(f"/v1/world-app/sources/{identifier}/runs",json=_report()).status_code==200
    initial=_enable(api,selected)
    scope=api.get("/v1/whoami").json()["scope"]
    claimed=None
    for _ in range(200):
        with psycopg.connect(os.environ["APP_DATABASE_URL"]) as conn:
            db.set_write_capability(conn)
            candidate=claim_task(conn,scopes={(scope["tenant_id"],scope["company_id"])},worker_id="synthetic-held-source-check",lease_seconds=30)
        if candidate is None:
            break
        if candidate.task_type==TASK and candidate.payload["watch_id"]==initial["watch_id"]:
            claimed=candidate
            break
        from memory_service_runtime.repository import fail_task
        with psycopg.connect(os.environ["APP_DATABASE_URL"]) as conn:
            db.set_write_capability(conn)
            fail_task(conn,candidate,error_code="isolated_other_task",retryable=False,retry_delay_seconds=0)
    assert claimed is not None
    _wake(api,identifier)
    same=api.get(f"{PREFIX}/selections/{identifier}").json()["watch"]
    assert same["version"]==initial["version"] and _reserved_task(api,same).task_id==claimed.task_id
    result=dispatch(claimed)
    with psycopg.connect(os.environ["APP_DATABASE_URL"]) as conn:
        db.set_write_capability(conn)
        assert succeed_task(conn,claimed,result=result)
    assert provider.posts==0


def test_queue_delay_preserves_legacy_hash_and_original_delayed_reservation(world):
    import psycopg
    from memory_service_runtime.repository import enqueue_task, request_sha256, IdempotencyConflict

    assert request_sha256("canonical-tenant","canonical-org","system.noop",{"x":1},5)=="8c43cbb337cbffc847b6cb87c934e912fde8086ab11464fc1274d05839ab68f6"
    assert request_sha256("canonical-tenant","canonical-org","system.noop",{"x":1},5,0)=="8c43cbb337cbffc847b6cb87c934e912fde8086ab11464fc1274d05839ab68f6"
    scope=world.w.clients["ic"].get("/v1/whoami").json()["scope"]
    with psycopg.connect(os.environ["APP_DATABASE_URL"]) as conn:
        arguments={"tenant_id":scope["tenant_id"],"organization_id":scope["company_id"],"task_type":"system.noop",
                   "idempotency_key":f"source-notification-delay:{uuid4()}","payload":{"purpose":"synthetic-delay"}}
        immediate=enqueue_task(conn,**{**arguments,"idempotency_key":f"source-notification-immediate:{uuid4()}"})
        assert immediate.task.available_at==immediate.task.created_at
        first=enqueue_task(conn,**arguments,delay_seconds=300)
        replay=enqueue_task(conn,**arguments,delay_seconds=300)
        assert first.created and not replay.created and first.task.task_id==replay.task.task_id
        assert first.task.available_at==replay.task.available_at
        assert (first.task.available_at-first.task.created_at).total_seconds()==300
        with pytest.raises(IdempotencyConflict):
            enqueue_task(conn,**arguments,delay_seconds=301)
        for invalid in (True,-1,86401,1.5,"5"):
            with pytest.raises(ValueError):
                enqueue_task(conn,**arguments,delay_seconds=invalid)


def test_provider_wrong_tenant_does_not_activate_and_scope_mapping_is_not_a_cross_product(world,provider,monkeypatch):
    api=world.w.clients["ic"]
    before=api.get(f"{PREFIX}/connection").json()["binding"]
    started=api.post(f"{PREFIX}/bindings/prepare",json={}).json()
    state=parse_qs(urlsplit(started["authorization_url"]).query)["state"][0]
    provider.tenant="synthetic-other-tenant"
    callback=api.get(f"{PREFIX}/oauth/callback",params={"state":state,"code":"synthetic-wrong-tenant-code"})
    assert callback.status_code==200
    proof=api.get(f"{PREFIX}/bindings/challenges/{started['challenge_id']}").json()
    assert proof["status"]=="failed" and proof["request"] is None and proof["error_code"]=="feishu_identity_mismatch"
    assert api.get(f"{PREFIX}/connection").json()["binding"]==before and provider.posts==0
    monkeypatch.setenv("TKOS_SOURCE_FEISHU_SCOPE_ID",str(uuid4()))
    assert api.get(f"{PREFIX}/connection").json()["status"]=="not_configured"
    assert api.post(f"{PREFIX}/bindings/prepare",json={}).status_code==503


def test_notification_operations_are_person_bound_and_readonly_cannot_write(world,provider,tmp_path):
    from fastapi.testclient import TestClient
    from memory_service_app.main import app
    from memory_service_runtime.governed import control
    from tests.test_world_v03_lifecycle_db import _run

    api=world.w.clients["ic"]
    bound,proof=_bind(api)
    selected=_select(api,world.made["T_prog"])
    identifier=selected["selection_id"]
    current=_enable(api,selected)
    token_file=tmp_path/"synthetic-reader.token"
    _run(control.issue_credential,scope_id=world.ids["scope_id"],principal_id=world.pid["ic"],label="synthetic-source-notification-reader",
         expires_in_days=1,token_file=str(token_file),read_only=True)
    reader=TestClient(app,headers={"Authorization":"Bearer "+token_file.read_text().strip()})
    token_file.unlink()
    assert reader.get(f"{PREFIX}/connection").status_code==200
    assert reader.get(f"{PREFIX}/selections/{identifier}").status_code==200
    for path,body in [("/bindings/prepare",{}),("/bindings",proof["submission"]),("/bindings/revoke",{"expected_version":bound["version"]}),
                      (f"/selections/{identifier}/enable",{"selection_version":selected["version"]}),
                      (f"/selections/{identifier}/disable",{"expected_version":current["version"]}),
                      (f"/selections/{identifier}/evaluate",{"expected_version":current["version"]}),
                      (f"/selections/{identifier}/retry",{"expected_version":current["version"]})]:
        response=reader.post(PREFIX+path,json=body)
        assert response.status_code==403, f"HTTP {response.status_code}"
    assert world.w.clients["owner"].get(f"{PREFIX}/selections/{identifier}").status_code==404
    assert world.w.clients["owner"].get(f"{PREFIX}/watches").json()["items"]==[]
    assert provider.posts==0


def test_oauth_codes_tokens_secrets_and_raw_state_are_absent_from_persisted_operational_payloads(world,provider):
    from memory_service_runtime.governed import db

    api=world.w.clients["ic"]
    _,started=_bind(api)
    raw_state=parse_qs(urlsplit(started["authorization_url"]).query)["state"][0]
    with db.transaction(api.headers["authorization"].removeprefix("Bearer ")) as (conn,ctx):
        serialized="".join(row["payload"] for row in conn.execute("SELECT payload::text FROM gov_world_source_notice_oauth WHERE scope_id=%s AND principal_id=%s",
            (ctx.scope_id,ctx.principal_id)).fetchall())
        serialized+="".join(row["payload"] for row in conn.execute("SELECT payload::text FROM gov_world_source_notice_bindings WHERE scope_id=%s AND principal_id=%s",
            (ctx.scope_id,ctx.principal_id)).fetchall())
    forbidden=[raw_state,"synthetic-app-secret-not-real","synthetic-user-token-not-real","synthetic-refresh-not-to-store",f"synthetic-code-{started['challenge_id']}"]
    if any(value in serialized for value in forbidden):
        pytest.fail("An OAuth secret was retained in operational state.",pytrace=False)


def test_old_success_without_new_activity_is_unknown_coverage_not_a_failure_alarm(world,provider):
    api=world.w.clients["ic"]
    _bind(api)
    selected=_select(api,world.made["T_prog"])
    identifier=selected["selection_id"]
    old=(datetime.now(timezone.utc)-timedelta(hours=2)).isoformat()
    assert api.post(f"/v1/world-app/sources/{identifier}/runs",json=_report(observed_at=old,started_at=old,finished_at=old)).status_code==200
    _enable(api,selected)
    checked=_step_worker(world,api,identifier)
    assert checked["state"]["phase"]=="idle" and provider.posts==0
    assert checked["coverage_currently_observed"] is False
    assert datetime.fromisoformat(checked["state"]["last_observation_at"])==datetime.fromisoformat(old)
