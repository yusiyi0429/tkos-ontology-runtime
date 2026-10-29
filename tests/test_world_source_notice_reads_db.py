"""Purpose-read authority and projection roots are exercised on real app-role PG."""
from dataclasses import replace
from datetime import datetime,timezone
import json
import os
from pathlib import Path
import time
from uuid import uuid4

import psycopg
import pytest

from tests.test_task_writeback_db import world,seeded_world  # noqa: F401
from tests.test_world_source_notifications_db import provider,_bind,_enable,_step_worker,_wake  # noqa: F401
from tests.test_world_app_sources_db import _prepared_definition,_select,_increment
from tests.test_world_app_sources_db import _confirm
from tests.test_world_app_source_corrections_db import _correct
from memory_service_runtime.governed import db,control
from memory_service_runtime.governed.errors import GovernedError
from memory_service_runtime.governed.world_source_notice_reads import read_context
from memory_service_runtime.governed.world_app_source_pending import unresolved
from memory_service_runtime.governed.world_app_source_notifications import TASK
from memory_service_runtime.governed.world_app_source_fields import review_fields
from memory_service_runtime.repository import claim_task,fail_task


pytestmark=[pytest.mark.db,pytest.mark.owner]


def _claim(api,watch,*,lease=60):
    scope=api.get("/v1/whoami").json()["scope"]
    for _ in range(200):
        with psycopg.connect(os.environ["APP_DATABASE_URL"]) as conn:
            db.set_write_capability(conn)
            task=claim_task(conn,tenant_id=scope["tenant_id"],organization_id=scope["company_id"],worker_id="synthetic-purpose-reader",lease_seconds=lease)
        if task is None:
            break
        if task.task_type==TASK and task.payload["watch_id"]==watch["watch_id"]:
            return task
        with psycopg.connect(os.environ["APP_DATABASE_URL"]) as conn:
            db.set_write_capability(conn)
            fail_task(conn,task,error_code="isolated_other_claim",retryable=False,retry_delay_seconds=0)
    pytest.fail("The isolated watch claim was unavailable.",pytrace=False)


def _prepared(world,provider,name):
    api=world.w.clients["ic"]
    _bind(api)
    task,selected,body,record=_prepared_definition(world,name)
    watch=_enable(api,selected)
    return api,task,selected,record,watch,_claim(api,watch)


def _invalid_date_pending(world,provider):
    api=world.w.clients["ic"]
    _bind(api)
    sentinel="synthetic-private-invalid-date-"+uuid4().hex
    target=world.w.create("owner","Task","eo",{"title":"Synthetic pending privacy","parent_ref":world.w.ref(world.made["M_est"])})["object_id"]
    world.w.act("owner","world_assign",target,{"principal_id":world.pid["ic"]})
    world.w.act("ic","world_revise_object",target,{"payload":{"blocks":{"plan":{"components":[
        {"id":"private-date","type":"plan_item","text":"A bounded plan","attributes":{"finish_date":"2026-11-01"}}]}}}})
    selected=_select(api,target)
    body=_increment(world.w,target,item_id="pending-privacy-"+uuid4().hex,field="plan/private-date/finish_date",value=sentinel)
    body["increment"]["items"][0]["quote"]=sentinel+"-quote"
    created=api.post(f"/v1/world-app/sources/{selected['selection_id']}/imports",json=body)
    assert created.status_code==200
    record=created.json()["imports"][0]
    assert record["status"]=="pending" and record["pending"]["code"]=="field_value_conflict"
    assert sentinel in record["pending"]["message"]
    return api,target,selected,record,sentinel,_claim(api,_enable(api,selected))


def _assert_metadata_only(projections,sentinel):
    if sentinel in json.dumps(projections,default=str):
        pytest.fail("The purpose projection retained synthetic source material.",pytrace=False)
    def inspect(value):
        if isinstance(value,dict):
            if {"message","summary","quote","value"}&value.keys():
                pytest.fail("The pending purpose projection retained an unneeded free-text field.",pytrace=False)
            for child in value.values():
                inspect(child)
        elif isinstance(value,list):
            for child in value:
                inspect(child)
    inspect(projections)


def test_invalid_date_material_stays_in_human_history_and_never_enters_any_pending_purpose_projection(world,provider):
    api,_,selected,record,sentinel,task=_invalid_date_pending(world,provider)
    human=api.get(f"/v1/world-app/work-items/{record['work_item']['item_id']}").json()["item"]
    assert sentinel in human["pending"]["summary"]
    with read_context(task) as (conn,ctx,reader):
        imports=reader.imports()
        work=reader.work_item(record["work_item"]["item_id"])
        pending=unresolved(conn,ctx,selected["selection_id"],reader=reader)
        raw={kind:conn.execute("SELECT gov_source_notice_read(%s,%s::uuid,NULL,NULL) AS result",(kind,identifier)).fetchone()["result"]
             for kind,identifier in [("imports",None),("work_item",record["work_item"]["item_id"]),
                 ("task_fields",record["import_id"]),("receipt",None),("event_links",str(uuid4()))]}
        _assert_metadata_only([imports,work,pending,raw],sentinel)
        assert set(imports[0]["pending"])=={"code","reason"}
        assert set(imports[0]["handler"])=={"role","principal_id"}
        assert work["payload"]["pending"]=={"reason":"semantic_conflict"}
        assert len(pending["unresolved"])==1 and pending["unresolved"][0]["pending"]["reason"]=="semantic_conflict"
        assert raw["task_fields"] is None
    # The human view remains complete; a limited consumer is not a data rewrite.
    reread=api.get(f"/v1/world-app/work-items/{record['work_item']['item_id']}").json()["item"]
    assert reread["pending"]==human["pending"]
    source=api.get("/v1/world-app/sources/imports",params={"selection_id":selected["selection_id"]}).json()["items"][0]
    assert source["item"]["value"]==sentinel and source["item"]["quote"]==sentinel+"-quote"
    assert sentinel in source["pending"]["message"]


def test_candidate_pending_projection_filters_real_parser_material_inside_the_rollback_sql_boundary(world,provider):
    _,_,_,record,sentinel,task=_invalid_date_pending(world,provider)
    sql=(Path(__file__).resolve().parents[1]/"src/memory_service_app/migrations/0054_source_notice_pending_metadata.sql").read_text()
    with control._connect() as conn:
        conn.execute(sql)
        context=conn.execute("SELECT gov_source_notice_read_context(%s::uuid,%s::uuid) AS result",(task.task_id,task.lease_token)).fetchone()["result"]
        assert context is not None
        projected={kind:conn.execute("SELECT gov_source_notice_read(%s,%s::uuid,NULL,NULL) AS result",(kind,identifier)).fetchone()["result"]
            for kind,identifier in [("imports",None),("work_item",record["work_item"]["item_id"]),
                ("task_fields",record["import_id"]),("receipt",None),("event_links",str(uuid4()))]}
        _assert_metadata_only(projected,sentinel)
        assert projected["imports"][0]["pending"]=={"code":"field_value_conflict","reason":"semantic_conflict"}
        assert projected["work_item"]["payload"]["pending"]=={"reason":"semantic_conflict"}
        assert projected["task_fields"] is None
        conn.rollback()


def test_live_purpose_has_exact_roots_and_no_raw_source_or_world_table_reads(world,provider):
    api,target,selected,record,watch,task=_prepared(world,provider,"purpose-own-root")
    other_target,other_selected,_,other_record=_prepared_definition(world,"purpose-other-root")
    human=api.get(f"/v1/world-app/sources/{selected['selection_id']}/runs").json()["business"]["unresolved"]
    with read_context(task) as (conn,ctx,reader):
        assert conn.read_only and ctx.access_level=="read"
        actual=unresolved(conn,ctx,selected["selection_id"],reader=reader)["unresolved"]
        assert len(actual)==len(human)==1 and actual[0]["next_step"]==human[0]["next_step"]
        assert actual[0]["work_item"]==human[0]["work_item"]
        row=reader.imports()[0]
        fields=reader.task_fields(row,target)
        assert set(fields["business"])=={"blocks","relations"} and "identity" not in fields
        with pytest.raises(GovernedError):
            reader.task_fields(row,other_target)
        with pytest.raises(GovernedError):
            reader.task_fields({"import_id":other_record["import_id"]},other_target)
        with pytest.raises(GovernedError):
            reader.work_item(other_record["work_item"]["item_id"])
        assert reader.receipt(receipt_id=other_record["source_receipt"]["receipt_id"]) is None
        with pytest.raises(GovernedError):
            reader.event_links(other_record["source_receipt"]["result"]["event_id"])
        with pytest.raises(GovernedError):
            unresolved(conn,ctx,other_selected["selection_id"],reader=reader)
        with pytest.raises(GovernedError):
            unresolved(conn,replace(ctx,principal_id=world.pid["owner"]),selected["selection_id"],reader=reader)
        with pytest.raises(GovernedError):
            unresolved(conn,replace(ctx,scope_id=str(uuid4())),selected["selection_id"],reader=reader)
        for table in ("gov_objects","gov_object_revisions","gov_world_events","gov_action_receipts","gov_world_app_source_imports","gov_world_app_work_items"):
            assert conn.execute(f"SELECT count(*) AS n FROM {table}").fetchone()["n"]==0
        with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
            with conn.transaction():
                conn.execute("INSERT INTO gov_world_events SELECT * FROM gov_world_events LIMIT 0")
        with pytest.raises(GovernedError) as denied:
            db.require_write(ctx)
        assert denied.value.code=="READ_ONLY_CREDENTIAL"


def test_no_context_forged_or_expired_claim_cannot_read_pending(world,provider):
    api,_,selected,_,watch,task=_prepared(world,provider,"purpose-bad-lease")
    with pytest.raises(GovernedError):
        with read_context(replace(task,lease_token=str(uuid4()))):
            pytest.fail("A forged lease admitted a purpose context.",pytrace=False)
    with psycopg.connect(os.environ["APP_DATABASE_URL"]) as conn:
        with pytest.raises(GovernedError):
            unresolved(conn,None,selected["selection_id"])
        db.set_write_capability(conn)
        assert conn.execute("SELECT gov_source_notice_read(%s,NULL,NULL,NULL)",("imports",)).fetchone()[0] is None
    with db.transaction(api.headers["authorization"].removeprefix("Bearer ")) as (_,human):
        dimensions=replace(human,assignments=[],access_level="read")
    with psycopg.connect(os.environ["APP_DATABASE_URL"]) as conn:
        db.set_write_capability(conn)
        with pytest.raises(GovernedError):
            unresolved(conn,dimensions,selected["selection_id"])
    # A real short lease expires; no clock or core-state substitute is used.
    with psycopg.connect(os.environ["APP_DATABASE_URL"]) as conn:
        db.set_write_capability(conn)
        fail_task(conn,task,error_code="synthetic-reclaim",retryable=True,retry_delay_seconds=0)
    short=_claim(api,watch,lease=1)
    with read_context(short) as (conn,ctx,reader):
        assert reader.imports()
        time.sleep(1.1)
        with pytest.raises(GovernedError):
            reader.imports()
        with pytest.raises(GovernedError):
            reader.receipt(action_key="not-an-authorized-key")


def test_another_live_watch_lease_cannot_be_mixed_with_this_task_or_expand_its_server_roots(world,provider):
    api,_,selected,_,_,task=_prepared(world,provider,"purpose-mixed-watch")
    _,second,_,_=_prepared_definition(world,"purpose-second-watch")
    other=_claim(api,_enable(api,second))
    with pytest.raises(GovernedError):
        with read_context(replace(task,lease_token=other.lease_token)):
            pytest.fail("A lease from another watch admitted this task.",pytrace=False)
    with pytest.raises(GovernedError):
        with read_context(replace(task,task_id=other.task_id)):
            pytest.fail("This lease admitted another watch's task.",pytrace=False)
    supplied=replace(task,payload={**task.payload,"selection_id":second["selection_id"],"principal_id":world.pid["owner"],"scope_id":str(uuid4())})
    with read_context(supplied) as (conn,ctx,reader):
        assert reader.context["selection_id"]==selected["selection_id"]
        with pytest.raises(GovernedError):
            unresolved(conn,ctx,second["selection_id"],reader=reader)


@pytest.mark.parametrize("loss",["binding","source","watch","membership"])
def test_every_purpose_read_rechecks_current_authority(world,provider,loss):
    api,_,selected,_,watch,task=_prepared(world,provider,f"purpose-loss-{loss}")
    restored=[]
    try:
        with read_context(task) as (conn,ctx,reader):
            assert reader.imports()
            if loss=="binding":
                bound=api.get("/v1/world-app/source-notifications/connection").json()["binding"]
                assert api.post("/v1/world-app/source-notifications/bindings/revoke",json={"expected_version":bound["version"]}).status_code==200
            elif loss=="source":
                assert api.post(f"/v1/world-app/sources/{selected['selection_id']}/revoke",json={"expected_version":1}).status_code==200
            elif loss=="watch":
                assert api.post(f"/v1/world-app/source-notifications/selections/{selected['selection_id']}/disable",json={"expected_version":watch["version"]}).status_code==200
            else:
                with control._connect() as owner:
                    control._begin(owner,world.ids["scope_id"])
                    restored=owner.execute("SELECT assignment_id,valid_to FROM gov_role_assignments WHERE scope_id=%s AND principal_id=%s AND active",
                        (world.ids["scope_id"],world.pid["ic"])).fetchall()
                    owner.execute("UPDATE gov_role_assignments SET valid_to=clock_timestamp()-interval '1 second' WHERE scope_id=%s AND principal_id=%s AND active",
                        (world.ids["scope_id"],world.pid["ic"]))
            with pytest.raises(GovernedError):
                reader.imports()
            with pytest.raises(GovernedError):
                unresolved(conn,ctx,selected["selection_id"],reader=reader)
    finally:
        if restored:
            with control._connect() as owner:
                control._begin(owner,world.ids["scope_id"])
                for row in restored:
                    owner.execute("UPDATE gov_role_assignments SET valid_to=%s WHERE scope_id=%s AND assignment_id=%s",
                        (row["valid_to"],world.ids["scope_id"],row["assignment_id"]))


def _review(api,world,target,record):
    corrected=_correct(world,target,record["source_receipt"]["result"]["event_id"])
    path=f"/v1/world-app/sources/imports/{record['import_id']}"
    impact=api.get(path+"/impact")
    assert impact.status_code==200
    result=api.post(path+"/reconcile",json=impact.json()["reconcile_request"])
    assert result.status_code==200
    return corrected,result.json()["review_work_item"]


def test_exact_current_field_review_is_shared_by_human_and_purpose_readers(world,provider):
    api,target,selected,record,_,task=_prepared(world,provider,"purpose-current-review")
    corrected,review=_review(api,world,target,record)
    component=record["task_request"]["command"]["action"]["params"]["payload"]["blocks"]["definition"]["components"][0]
    prepared=api.post("/v1/world-app/task-changes/prepare",json={"task_id":target,
        "source":{"event_ref":f"event:{corrected}","conclusion_id":"purpose-reviewed-outcome","source_version":"review-v2",
                  "classification":"decision","quote":"The exact affected outcome was reviewed."},
        "change":{"kind":"component","block_id":"definition","component_id":component["id"],"create_type":"outcome",
                  "changes":{"text":"The exact reviewed outcome."}}})
    assert prepared.status_code==200
    request=prepared.json()["request"]
    attached=api.post(f"/v1/world-app/work-items/{review['item_id']}/request",json={"expected_version":review["version"],"request":request})
    assert attached.status_code==200
    submitted=api.post(f"/v1/world-app/work-items/{review['item_id']}/submit",json={"expected_version":attached.json()["item"]["version"],
        "confirmation":_confirm(request)["confirmation"]})
    assert submitted.status_code==200
    human=api.get(f"/v1/world-app/sources/{selected['selection_id']}/runs").json()["business"]["unresolved"]
    assert human==[]
    with read_context(task) as (conn,ctx,reader):
        rows=unresolved(conn,ctx,selected["selection_id"],reader=reader)["unresolved"]
        assert rows==[]
        projected=reader.task_fields(reader.imports()[0],target)
        assert projected["business"]["blocks"][0]["components"][0]["text"]=="The exact reviewed outcome."


def test_worker_uses_current_source_review_proof_and_updates_the_original_personal_reminder(world,provider):
    api=world.w.clients["ic"]
    _bind(api)
    target,selected,_,record=_prepared_definition(world,"notice-authoritative-review")
    identifier=selected["selection_id"]
    _enable(api,selected)
    first=_step_worker(world,api,identifier)
    assert first["state"]["kind"]=="needs_person" and first["state"]["delivery_state"]=="delivered"
    corrected,review=_review(api,world,target,record)
    _wake(api,identifier)
    outstanding=_step_worker(world,api,identifier)
    assert outstanding["state"]["issue_id"]==first["state"]["issue_id"] and provider.posts==1
    component=record["task_request"]["command"]["action"]["params"]["payload"]["blocks"]["definition"]["components"][0]
    prepared=api.post("/v1/world-app/task-changes/prepare",json={"task_id":target,
        "source":{"event_ref":f"event:{corrected}","conclusion_id":"notice-exact-review","source_version":"review-v2",
                  "classification":"decision","quote":"Review this exact affected outcome."},
        "change":{"kind":"component","block_id":"definition","component_id":component["id"],"create_type":"outcome",
                  "changes":{"text":"The exact outcome after current-source review."}}})
    assert prepared.status_code==200
    request=prepared.json()["request"]
    attached=api.post(f"/v1/world-app/work-items/{review['item_id']}/request",json={"expected_version":review["version"],"request":request})
    assert attached.status_code==200
    submitted=api.post(f"/v1/world-app/work-items/{review['item_id']}/submit",json={"expected_version":attached.json()["item"]["version"],
        "confirmation":_confirm(request)["confirmation"]})
    assert submitted.status_code==200
    assert api.get(f"/v1/world-app/sources/{identifier}/runs").json()["business"]["unresolved"]==[]
    _wake(api,identifier)
    recovered=_step_worker(world,api,identifier)
    assert recovered["state"]["phase"]=="recovered"
    assert recovered["state"]["message_id"]==first["state"]["message_id"]
    assert provider.posts==1 and provider.puts==1


def test_pinned_current_state_matches_the_original_human_projection_without_rich_neighbor_reads(world,provider):
    api=world.w.clients["ic"]
    _bind(api)
    target=world.w.create("owner","Task","eo",{"title":"Synthetic exact state projection","parent_ref":world.w.ref(world.made["M_est"])})["object_id"]
    world.w.act("owner","world_assign",target,{"principal_id":world.pid["ic"]})
    selected=_select(api,target)
    result=api.post(f"/v1/world-app/sources/{selected['selection_id']}/imports",json=_increment(world.w,target,item_id="purpose-pinned-state"))
    assert result.status_code==200
    assert result.json()["imports"][0]["status"]=="completed"
    rich=api.get(f"/v1/world/objects/{target}").json()["records"]["latest_state"]
    field={"kind":"state","block_id":"current_state"}
    with db.transaction(api.headers["authorization"].removeprefix("Bearer ")) as (conn,ctx):
        finite=review_fields(conn,ctx,target,field,None)["records"]["latest_state"]
    expected=next(row["value"] for row in rich["blocks"] if row["id"]=="current_state")
    assert finite["blocks"][0]["value"]==expected
    task=_claim(api,_enable(api,selected))
    with read_context(task) as (_,_,reader):
        purpose=reader.task_fields(reader.imports()[0],target)["records"]["latest_state"]
        assert purpose==finite


def test_migration_function_executes_component_state_relation_receipt_and_correction_branches_before_commit(world,provider):
    api,target,selected,record,_,task=_prepared(world,provider,"purpose-migration-all-branches")
    submitted=api.post(f"/v1/world-app/work-items/{record['work_item']['item_id']}/submit",json={
        "expected_version":record["work_item"]["version"],"confirmation":_confirm(record["task_request"])["confirmation"]})
    assert submitted.status_code==200
    corrected,_=_review(api,world,target,record)
    sources=[]
    for field,value in [("state/current_state","The current bounded progress."),("depends_on",[world.w.ref(world.made["T_assigned"])])]:
        choice=_select(api,target)
        got=api.post(f"/v1/world-app/sources/{choice['selection_id']}/imports",json=_increment(world.w,target,
            item_id="purpose-migration-"+field.replace("/","-"),field=field,value=value))
        assert got.status_code==200
        assert got.json()["imports"][0]["status"]==("completed" if field.startswith("state/") else "task_prepared")
        sources.append((_claim(api,_enable(api,choice)),got.json()["imports"][0]))
    sql=(Path(__file__).resolve().parents[1]/"src/memory_service_app/migrations/0054_source_notice_pending_metadata.sql").read_text()
    # Only replacement DDL runs as owner and always rolls back. Every business
    # record and real claim above was created through app HTTP / Runtime queue.
    with control._connect() as conn:
        conn.execute(sql)
        def call(kind,identifier=None,key=None,version=None):
            return conn.execute("SELECT gov_source_notice_read(%s,%s::uuid,%s,%s) AS result",(kind,identifier,key,version)).fetchone()["result"]
        def enter(claim):
            value=conn.execute("SELECT gov_source_notice_read_context(%s::uuid,%s::uuid) AS result",(claim.task_id,claim.lease_token)).fetchone()["result"]
            assert value is not None
        enter(task)
        assert call("imports") and call("work_item",record["work_item"]["item_id"])
        assert call("task_fields",record["import_id"])["field"]["kind"]=="component"
        assert call("task_fields",str(uuid4())) is None
        assert call("receipt",key=record["task_request"]["command"]["action"]["idempotency_key"])["receipt_id"]==submitted.json()["item"]["result"]["receipt"]["receipt_id"]
        assert call("receipt",key="unrelated-notification-key") is None
        assert call("event_links",record["source_receipt"]["result"]["event_id"])["corrected_by"]==[corrected]
        assert call("event_links",str(uuid4())) is None
        for claim,source in sources:
            enter(claim)
            data=call("task_fields",source["import_id"])
            assert data["field"]["kind"] in {"state","depends_on"}
            assert call("work_item",record["work_item"]["item_id"]) is None
        conn.rollback()


@pytest.mark.parametrize("field",["state/current_state","depends_on"])
def test_current_state_and_dependency_reviews_match_human_proof_and_stay_unverified_after_a_competing_change(world,provider,field):
    api=world.w.clients["ic"]
    _bind(api)
    target=world.w.create("owner","Task","eo",{"title":"Synthetic current review branch","parent_ref":world.w.ref(world.made["M_est"])})["object_id"]
    world.w.act("owner","world_assign",target,{"principal_id":world.pid["ic"]})
    selected=_select(api,target)
    value="Original bounded progress." if field.startswith("state/") else [world.w.ref(world.made["T_assigned"])]
    got=api.post(f"/v1/world-app/sources/{selected['selection_id']}/imports",json=_increment(world.w,target,
        item_id="purpose-current-"+field.replace("/","-"),field=field,value=value))
    assert got.status_code==200
    record=got.json()["imports"][0]
    if field=="depends_on":
        original=api.post(f"/v1/world-app/work-items/{record['work_item']['item_id']}/submit",json={
            "expected_version":record["work_item"]["version"],"confirmation":_confirm(record["task_request"])["confirmation"]})
        assert original.status_code==200
    corrected,review=_review(api,world,target,record)
    change=({"kind":"state","block_id":"current_state","value":{"text":"Current progress after exact review."}}
        if field.startswith("state/") else {"kind":"depends_on","add":[world.w.ref(world.made["T_prog"])]})
    prepared=api.post("/v1/world-app/task-changes/prepare",json={"task_id":target,
        "source":{"event_ref":f"event:{corrected}","conclusion_id":"current-branch-review","source_version":"review-v2",
                  "classification":"decision","quote":"Review this exact current field."},"change":change})
    assert prepared.status_code==200
    request=prepared.json()["request"]
    attached=api.post(f"/v1/world-app/work-items/{review['item_id']}/request",json={"expected_version":review["version"],"request":request})
    assert attached.status_code==200
    submitted=api.post(f"/v1/world-app/work-items/{review['item_id']}/submit",json={"expected_version":attached.json()["item"]["version"],
        "confirmation":_confirm(request)["confirmation"]})
    assert submitted.status_code==200
    task=_claim(api,_enable(api,selected))
    with read_context(task) as (conn,ctx,reader):
        assert unresolved(conn,ctx,selected["selection_id"],reader=reader)["unresolved"]==[]
    assert api.get(f"/v1/world-app/sources/{selected['selection_id']}/runs").json()["business"]["unresolved"]==[]
    if field.startswith("state/"):
        world.w.act("ic","world_refresh_state",params={"payload":{"subject_ref":world.w.ref(target),
            "as_of":datetime.now(timezone.utc).isoformat(),"payload_type":"execution_state","title":"Synthetic competing field",
            "source_event_refs":[f"event:{corrected}"],"blocks":{"current_state":{"text":"A subsequent independent state."}}}})
    else:
        world.w.act("ic","world_relate",target,{"field":"depends_on","refs":value})
    human=api.get(f"/v1/world-app/sources/{selected['selection_id']}/runs").json()["business"]["unresolved"]
    assert human[0]["source_review_verification"]["reason"]=="review_current_field_unverified"
    with read_context(task) as (conn,ctx,reader):
        current=unresolved(conn,ctx,selected["selection_id"],reader=reader)["unresolved"]
        assert current[0]["source_review_verification"]==human[0]["source_review_verification"]


def test_unrelated_completed_review_exposes_only_receipt_metadata_and_never_other_task_payload(world,provider):
    api,target,selected,record,_,task=_prepared(world,provider,"purpose-wrong-review-target")
    _,review=_review(api,world,target,record)
    other,_,_,foreign=_prepared_definition(world,"purpose-unrelated-request")
    request=foreign["task_request"]
    attached=api.post(f"/v1/world-app/work-items/{review['item_id']}/request",json={"expected_version":review["version"],"request":request})
    assert attached.status_code==200
    submitted=api.post(f"/v1/world-app/work-items/{review['item_id']}/submit",json={"expected_version":attached.json()["item"]["version"],
        "confirmation":_confirm(request)["confirmation"]})
    assert submitted.status_code==200
    receipt_id=submitted.json()["item"]["result"]["receipt"]["receipt_id"]
    human=api.get(f"/v1/world-app/sources/{selected['selection_id']}/runs").json()["business"]["unresolved"]
    assert human[0]["source_review_verification"]["reason"]=="review_target_mismatch"
    with read_context(task) as (conn,ctx,reader):
        held=reader.work_item(review["item_id"])
        assert held["payload"]["request"]["command"]["action"]["params"]=={}
        known=reader.receipt(receipt_id=receipt_id)
        assert set(known)=={"receipt_id","request_hash","principal_id","action_type","recorded_at","status"}
        assert "result" not in known
        rows=unresolved(conn,ctx,selected["selection_id"],reader=reader)["unresolved"]
        assert rows[0]["source_review_verification"]["reason"]=="review_target_mismatch"
        with pytest.raises(GovernedError):
            reader.task_fields(reader.imports()[0],other)
