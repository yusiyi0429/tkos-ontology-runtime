"""Bounded source increments reuse existing fact/state/Task paths; no background identity or executor."""
from datetime import datetime, timezone
import json
from uuid import UUID

import psycopg

from . import canon, checkpoints, db, readers, service, task_writeback_routes as task_writeback, world_v03_readers
from .errors import GovernedError
from .models import ActionRequest
from .task_quality import repair_fields
from .world_app_routes import TaskRequest, prepare_task
from .world_app_sources_guards import assert_selection_current, assert_source_history, assert_managed_record_source, require_source_person
from .world_app_sources_mapping import map_item
from .world_app_sources_models import SourceChoice, SourceItem
from .world_app_source_corrections import evidence_status
from .world_v03_models import parse_ref
from . import world_app_sources_store as sources


_TERMINAL = {"completed", "task_prepared", "pending", "blocked", "committed_unverified", "empty"}


def _fingerprint(item):
    return canon.digest(item.model_dump(mode="json", exclude={"source_event_ref"}))


def _work_item(conn, ctx, current, *, request=None, reason=None, message=None):
    # #281 is an explicit delivery dependency, not a second business store.
    from . import world_app_requests as work_items

    item = current["payload"].get("item") or {}
    pending = None if request else {"summary": f"来源增量待处理：{message} 处理人：{ctx.principal_id}",
        "reason": reason, "source_ref": f"source-import:{current['import_id']}", "target_ref": item.get("target_ref")}
    saved = work_items.create(conn, ctx, f"source-work:{current['import_id']}", "来源增量待处理", {
        "pending": pending, "request": request.model_dump(mode="json") if request else None}, "task_request" if request else "pending")
    return {"item_id": str(saved["item_id"]), "version": saved["version"], "status": saved["status"]}


def _pending(import_id, token, code, message, reason="source_incomplete", *, authority=None):
    with db.transaction(token) as (conn, ctx):
        require_source_person(conn, ctx, write=True)
        current = sources.imported(conn, ctx, import_id)
        if current["status"] in _TERMINAL:
            return current
        work = _work_item(conn, ctx, current, reason=reason, message=message)
        return sources.advance_import(conn, ctx, current, "pending", {**current["payload"],
            "candidate_ready_at": current["payload"].get("candidate_ready_at") or datetime.now(timezone.utc).isoformat(),
            "pending": {"code": code, "reason": reason, "message": message}, "work_item": work,
            "handler": {"role": "current_person", "principal_id": ctx.principal_id},
            "required_authority": authority or current["payload"].get("required_authority"),
            "source_status": "version_unresolved" if code == "source_version_relation_unknown" else current["payload"].get("source_status", "active")})


def receive_increment(selection_id, body, token):
    increment = body.increment
    with db.transaction(token) as (conn, ctx):
        require_source_person(conn, ctx, write=True)
        selected = assert_selection_current(conn, ctx, selection_id, body.selection_version)
        choice = SourceChoice.model_validate(selected["payload"]["choice"])
        if choice.source.source_id != increment.source_id or increment.origin_scope_id not in {None, UUID(ctx.scope_id)}:
            raise GovernedError("SOURCE_SCOPE_MISMATCH", "The source identity or originating company does not match the selected destination.", status=403)
        if choice.version_scope == "selected_snapshot" and choice.selected_snapshot != increment.snapshot_version:
            raise GovernedError("SOURCE_VERSION_NOT_SELECTED", "This source snapshot was not selected for transfer.", status=403)
        metadata = {"source": choice.source.model_dump(mode="json"), "snapshot_version": increment.snapshot_version,
                    "received_at": datetime.now(timezone.utc).isoformat(),
                    "source_ready_at": increment.source_ready_at and increment.source_ready_at.isoformat(),
                    "source_status": "active"}
        made = []
        if not increment.items:
            key = "source-empty:" + canon.digest({"selection": selection_id, "version": body.selection_version, "batch": increment.batch_id})
            fingerprint = canon.digest(increment.model_dump(mode="json"))
            current = sources.create_import(conn, ctx, selected, key, increment.batch_id, increment.snapshot_version,
                                            fingerprint, {**metadata, "item": None})
            if current["status"] == "received":
                assert_source_history(selected["payload"]["choice"], current["payload"].get("source_ready_at"))
                current = sources.advance_import(conn, ctx, current, "empty", {**current["payload"], "meaning": "no_business_increment"})
            return [sources.import_view(current)]
        for item in increment.items:
            key = "source-import:" + canon.digest({"selection": selection_id, "version": body.selection_version,
                                                 "item": item.item_id, "item_version": item.item_version})
            current = sources.create_import(conn, ctx, selected, key, item.item_id, item.item_version,
                                            _fingerprint(item), {**metadata, "item": item.model_dump(mode="json")})
            if current["status"] == "received":
                assert_source_history(selected["payload"]["choice"], current["payload"].get("source_ready_at"))
            made.append(str(current["import_id"]))
    return [sources.import_view(process_import(import_id, token)) for import_id in made]


def _source_content(source, item):
    return {"format": "world-source-evidence/0.1", "source": {"adapter": source["adapter"], "source_id": source["source_id"],
                "item_id": item.item_id, "item_version": item.item_version, "locator": item.locator or source["locator"]},
            "classification": item.classification, "quote": item.quote, "field_key": item.field_key, "value": item.value,
            "formal_business_approval": False}


def _record_command(current, item):
    source = current["payload"]["source"]
    key = "source-event:" + canon.digest({"selection": str(current["selection_id"]), "version": current["selection_version"],
                                          "item": item.item_id, "item_version": item.item_version})
    links = list(dict.fromkeys([*item.links, *([source["locator"]] if source["locator"].startswith(("https://", "http://")) else [])]))
    return ActionRequest.model_validate({"contract_version": "tkos.world/0.3", "action_type": "world_record_event", "target": None,
        "expected_versions": [], "idempotency_key": key, "reason": "获准来源必要增量，尚无字段业务批准",
        "params": {"category": "other", "subject_refs": [item.target_ref], "occurred_at": item.occurred_at.isoformat(),
                   "content": {"text": canon.canonicalize(_source_content(source, item)).decode("utf-8"), "refs": [], "artifacts": links},
                   "declaration": {"scene": item.target_ref, "trigger": f"来源增量 {current['import_id']}",
                                   "human_acceptance": {"required": False}}}})


def _event(conn, ctx, event_id):
    rows = world_v03_readers.event_rows(conn, ctx, "e.event_id=%s::uuid", [event_id], about=None)
    events = world_v03_readers.event_views(conn, ctx, rows)
    if not events:
        raise GovernedError("NOT_FOUND", "The source event was not found in this company.")
    return events[0]


def _existing_fact(conn, ctx, current, item):
    previous = conn.execute("""WITH latest AS (
        SELECT DISTINCT ON (import_id) * FROM gov_world_app_source_imports
        WHERE scope_id=%s AND principal_id=%s ORDER BY import_id,version DESC
    ) SELECT * FROM latest WHERE import_id<>%s AND source_item_id=%s AND source_version=%s
        AND source_event_id IS NOT NULL AND payload->'source'->>'adapter'=%s AND payload->'source'->>'source_id'=%s
        ORDER BY recorded_at LIMIT 1""", (ctx.scope_id, ctx.principal_id, current["import_id"], item.item_id, item.item_version,
        current["payload"]["source"]["adapter"], current["payload"]["source"]["source_id"])).fetchone()
    if previous:
        if previous["source_hash"] != current["source_hash"]:
            raise GovernedError("SOURCE_VERSION_CONFLICT", "An already recorded item version has different facts or placement.", status=409)
        return _event(conn, ctx, str(previous["source_event_id"]))
    if item.source_event_ref:
        event = _event(conn, ctx, item.source_event_ref.removeprefix("event:"))
        try:
            content = json.loads((event["content"] or {}).get("text", ""))
        except (ValueError, TypeError):
            content = None
        matches = content == _source_content(current["payload"]["source"], item)
        if isinstance(content, dict) and content.get("taskRepair") == item.item_id:
            evidence = content.get("source") or {}
            proposed = content.get("proposedChange") or {}
            task_id = parse_ref(item.target_ref)["object_id"]
            task = world_v03_readers.read_object(conn, ctx, task_id)
            field_keys = [field["key"] for field in repair_fields(task) if field["label"] == proposed.get("field")]
            if len(field_keys) > 1:
                raise GovernedError("SOURCE_EVIDENCE_AMBIGUOUS", "The existing Chat event's display label identifies multiple Task fields; clarify the exact source field before reuse.", status=409)
            matches = (content.get("taskId") == task_id
                       and content.get("classification") == item.classification and evidence.get("version") == item.item_version
                       and evidence.get("quote") == item.quote and proposed.get("value") == item.value
                       and field_keys == [item.field_key])
        refs = [ref["ref"] for ref in event["subject_refs"]]
        moment = datetime.fromisoformat(event["occurred_at"].replace("Z", "+00:00"))
        if not matches or refs != [item.target_ref] or moment != item.occurred_at or event["action"] != "world_record_event":
            raise GovernedError("SOURCE_EVIDENCE_MISMATCH", "The existing event does not prove this exact bounded source increment.", status=409)
        return event
    return None


def _record_source(import_id, token):
    with db.transaction(token) as (conn, ctx):
        require_source_person(conn, ctx, write=True)
        current = sources.imported(conn, ctx, import_id)
        if current["status"] != "event_prepared":
            return current
        item = SourceItem.model_validate(current["payload"]["item"])
        existing = _existing_fact(conn, ctx, current, item)
        if existing:
            proof = readers.action_receipt(conn, ctx, existing["action_id"])["receipt"]
            return sources.advance_import(conn, ctx, current, "event_recorded", {
                **current["payload"], "source_receipt": proof, "source_record_reused": True}, source_event_id=existing["event_id"])
        action = ActionRequest.model_validate(current["payload"]["event_command"])
        receipt = service.execute_action(conn, ctx, action, before_write=lambda: assert_managed_record_source(conn, ctx, action))
        return sources.advance_import(conn, ctx, current, "event_recorded", {
            **current["payload"], "source_receipt": receipt, "source_record_reused": False}, source_event_id=receipt["result"]["event_id"])


def _prepare_change(import_id, token):
    with db.transaction(token) as (conn, ctx):
        require_source_person(conn, ctx, write=True)
        current = sources.imported(conn, ctx, import_id)
        if current["status"] != "event_recorded":
            return current
        assert_selection_current(conn, ctx, current["selection_id"], current["selection_version"])
        item = SourceItem.model_validate(current["payload"]["item"])
        mapping = current["payload"]["mapping"]
        source_ref = f"event:{current['source_event_id']}"
    incoming = task_writeback.PrepareChange.model_validate({"task_id": parse_ref(item.target_ref)["object_id"],
        "source": {"event_ref": source_ref, "conclusion_id": item.item_id, "source_version": item.item_version,
                   "classification": item.classification, "quote": item.quote, "locator": item.locator}, "change": mapping["change"]})
    card = prepare_task(incoming, token)
    if not card["request"]:
        if card["status"] == "already_present":
            with db.transaction(token) as (conn, ctx):
                require_source_person(conn, ctx, write=True)
                current = sources.imported(conn, ctx, import_id)
                return sources.advance_import(conn, ctx, current, "completed", {**current["payload"], "meaning": "already_present", "card": card})
        return _pending(import_id, token, card.get("reason", card["status"]), "当前来源或字段差异仍需明确处理。", "semantic_conflict")
    request = card["request"]
    command = request["command"]
    command["action"]["idempotency_key"] = f"source-task:{import_id}:{current['selection_version']}"
    command["action"]["reason"] += f" [source-selection:{current['selection_id']}@{current['selection_version']};import:{import_id}]"
    command["approval_digest"] = canon.digest({key: value for key, value in command.items() if key != "approval_digest"})
    request["digest"] = canon.digest({key: value for key, value in request.items() if key != "digest"})
    prepared = TaskRequest.model_validate(request)
    with db.transaction(token) as (conn, ctx):
        require_source_person(conn, ctx, write=True)
        current = sources.imported(conn, ctx, import_id)
        if current["status"] != "event_recorded":
            return current
        assert_selection_current(conn, ctx, current["selection_id"], current["selection_version"])
        service.prepare_action(conn, ctx, prepared.command.action)
        effective = task_writeback._bound_action(prepared.command)
        if effective.action_type == "world_refresh_state":
            effective = task_writeback._state_action(conn, ctx, prepared.command.baseline, effective)
        payload = {**current["payload"], "task_request": prepared.model_dump(mode="json"),
            "candidate_ready_at": datetime.now(timezone.utc).isoformat(),
            "managed_action_type": effective.action_type, "managed_target": effective.target and effective.target.model_dump(mode="json"),
            "managed_expected_versions": [entry.model_dump(mode="json") for entry in effective.expected_versions],
            "managed_params_hash": canon.digest(effective.params.model_dump(mode="json", exclude_none=True)),
            "handler": {"role": "current_person", "principal_id": ctx.principal_id}, "required_authority": card["required_handler"]}
        if not mapping["ordinary_fact"]:
            payload["work_item"] = _work_item(conn, ctx, current, request=prepared)
        return sources.advance_import(conn, ctx, current, "task_prepared", payload,
                                      managed_action_key=prepared.command.action.idempotency_key)


def _verify_state(current, token):
    request = TaskRequest.model_validate(current["payload"]["task_request"])
    result = task_writeback.verify_change(task_writeback.VerifyTaskChange(command=request.command), token,
                                         expected_actor_id=str(request.binding.principal_id))
    return {**result, "verification_command": request.command.model_dump(mode="json")}


def _write_state(import_id, token):
    with db.transaction(token) as (conn, ctx):
        require_source_person(conn, ctx, write=True)
        current = sources.imported(conn, ctx, import_id)
        if current["status"] not in {"task_prepared", "state_submitting"}:
            return current
        if not current["payload"]["mapping"]["ordinary_fact"]:
            return current
        if current["status"] == "task_prepared":
            current = sources.advance_import(conn, ctx, current, "state_submitting", current["payload"])
    proof = _verify_state(current, token)
    if proof["recorded"]:
        result = proof
    elif proof["stale_baseline"]:
        return _pending(import_id, token, "target_or_state_changed", "任务或状态已改变，保留原请求等待重新审阅。", "semantic_conflict")
    else:
        request = TaskRequest.model_validate(current["payload"]["task_request"])
        result = task_writeback.execute_task_change(request.command, token)
    result = {**result, "verification_command": proof["verification_command"]}
    checkpoints.checkpoint("world_source_state_committed", {"import_id": import_id, "receipt_id": result["receipt"]["receipt_id"]})
    try:
        with db.transaction(token) as (conn, ctx):
            require_source_person(conn, ctx, write=True)
            current = sources.imported(conn, ctx, import_id)
            status = "completed" if result["readback"] in {"verified", "verified_but_superseded"} else "committed_unverified"
            return sources.advance_import(conn, ctx, current, status, {**current["payload"], "result": result})
    except (GovernedError, psycopg.Error):
        return {**current, "status": "committed_unverified", "payload": {**current["payload"], "result": result, "receipt_synced": False}}


def process_import(import_id, token):
    with db.transaction(token) as (conn, ctx):
        require_source_person(conn, ctx, write=True)
        current = sources.imported(conn, ctx, import_id)
        if current["status"] in _TERMINAL:
            if current["status"] != "task_prepared" or not current["payload"]["mapping"]["ordinary_fact"]:
                return current
        item = SourceItem.model_validate(current["payload"]["item"])
        selected = sources.selection(conn, ctx, current["selection_id"])
        choice = SourceChoice.model_validate(selected["payload"]["choice"])
        if current["status"] == "received":
            problem = None
            if choice.source.adapter == "tianshu-meeting-v2.sample" or item.constraint == "pending_contract_unverified":
                problem = (("source_instance_read_only", "TK实例写死只读，不能借本人操作入口恢复服务写入。", "authority_missing")
                           if choice.source.instance == "tk" else
                           ("pending_contract_unverified", "会议来源格式及逐项确认尚未完成接入，保留固定契约核对。", "source_incomplete"))
            elif item.constraint == "upstream_blocked" or item.classification in {"suggestion", "question", "unknown"}:
                problem = ("needs_decision", "建议、问题或未明分类需先明确，尚未作字段决定。", "needs_decision")
            elif not item.target_ref or parse_ref(item.target_ref)["object_id"] not in {str(value) for value in choice.target_task_ids}:
                problem = ("target_unknown", "没有选择准确Task映射，不猜测创建或挂载。", "target_unknown")
            elif item.quote is None or item.occurred_at is None:
                problem = ("source_incomplete", "缺少必要依据或真实事实时点，不能用处理时刻补作事实时间。", "source_incomplete")
            elif sources.other_material_version(conn, ctx, current):
                problem = ("source_version_relation_unknown", "同一来源项已有另一版本记录，须明确更正/版本关系，不自动覆盖。", "semantic_conflict")
            if not problem:
                try:
                    task = world_v03_readers.read_object(conn, ctx, parse_ref(item.target_ref)["object_id"])
                    mapping = map_item(task, item)
                except GovernedError as exc:
                    if exc.code != "NOT_FOUND":
                        raise
                    mapping = {"status": "pending", "reason": "target_unknown", "message": "当前范围无法读到所映射Task。"}
                if mapping["status"] == "pending":
                    problem = (mapping["reason"], mapping["message"], "target_unknown" if mapping["reason"] == "target_unknown" else "semantic_conflict")
            if not problem:
                command = _record_command(current, item)
                current = sources.advance_import(conn, ctx, current, "event_prepared", {
                    **current["payload"], "mapping": mapping, "event_command": command.model_dump(mode="json"),
                    "event_command_hash": canon.digest(command.model_dump(mode="json", exclude_none=True)),
                    "required_authority": {"role": "Task DRI or Mission DRI", "principal_id": task["business"]["attributes"].get("responsible")}},
                    event_action_key=command.idempotency_key)
    if current["status"] == "received":
        return _pending(import_id, token, *problem)
    try:
        if current["status"] == "event_prepared":
            checkpoints.checkpoint("world_source_event_intent_saved", {"import_id": import_id,
                "selection_id": str(current["selection_id"]), "selection_version": current["selection_version"]})
            current = _record_source(import_id, token)
        if current["status"] == "event_recorded":
            checkpoints.checkpoint("world_source_fact_recorded", {"import_id": import_id, "source_event_id": str(current["source_event_id"])})
            current = _prepare_change(import_id, token)
        if current["status"] in {"task_prepared", "state_submitting"} and current["payload"]["mapping"]["ordinary_fact"]:
            checkpoints.checkpoint("world_source_task_prepared", {"import_id": import_id,
                "selection_id": str(current["selection_id"]), "selection_version": current["selection_version"]})
            current = _write_state(import_id, token)
        return current
    except GovernedError as exc:
        reason = "authority_missing" if exc.code in {"FORBIDDEN", "READ_ONLY_CREDENTIAL", "SOURCE_AUTHORIZATION_CHANGED", "SOURCE_READ_ONLY", "SOURCE_HISTORY_REQUIRED", "SOURCE_HISTORY_UNVERIFIED", "SOURCE_HISTORY_OUTSIDE"} else "semantic_conflict"
        return _pending(import_id, token, exc.code, exc.message, reason)


def source_result(import_id, token):
    submission = None
    with db.transaction(token) as (conn, ctx):
        require_source_person(conn, ctx)
        current = sources.imported(conn, ctx, import_id)
        selected = sources.selection(conn, ctx, current["selection_id"])
        response = {"import": sources.import_view(current), "source_authorization_current": (
            selected["status"] == "active" and selected["version"] == current["selection_version"]),
            "source_record": None, "task_verification": None}
        if current["source_event_id"]:
            event = _event(conn, ctx, str(current["source_event_id"]))
            response["source_record"] = {"receipt": readers.action_receipt(conn, ctx, event["action_id"])["receipt"], "event": event}
        elif current["payload"].get("event_command"):
            row = conn.execute("""SELECT * FROM gov_action_receipts WHERE scope_id=%s AND principal_id=%s AND idempotency_key=%s""",
                (ctx.scope_id, ctx.principal_id, current["event_action_key"])).fetchone()
            if row:
                if row["request_hash"] != current["payload"]["event_command_hash"]:
                    raise GovernedError("SOURCE_RECEIPT_MISMATCH", "The source record key was used for another exact request.", status=409)
                event = _event(conn, ctx, str(row["result"]["event_id"]))
                response["source_record"] = {"receipt": readers.action_receipt(conn, ctx, str(row["receipt_id"]))["receipt"], "event": event}
        request = current["payload"].get("task_request")
        if request and not current["payload"]["mapping"]["ordinary_fact"]:
            from . import world_app_requests as work_items

            saved = work_items.get(conn, ctx, current["payload"]["work_item"]["item_id"])
            held = saved["payload"].get("request")
            if held is None or held["digest"] != request["digest"]:
                response["observation_status"] = "work_item_replaced"
            else:
                submission = saved["payload"].get("submission")
        if request:
            action_key = request["command"]["action"]["idempotency_key"]
            known = conn.execute("SELECT receipt_id,request_hash FROM gov_action_receipts WHERE scope_id=%s AND principal_id=%s AND idempotency_key=%s",
                                (ctx.scope_id, ctx.principal_id, action_key)).fetchone()
            if known:
                response["known_task_receipt"] = readers.action_receipt(conn, ctx, str(known["receipt_id"]))["receipt"]
                if not current["payload"]["mapping"]["ordinary_fact"]:
                    recorded = conn.execute("""SELECT payload->'execution_timing' AS timing FROM gov_world_app_source_imports
                        WHERE scope_id=%s AND principal_id=%s AND import_id=%s
                          AND payload->'execution_timing'->>'execution_hash'=%s ORDER BY version DESC LIMIT 1""",
                        (ctx.scope_id, ctx.principal_id, current["import_id"], known["request_hash"])).fetchone()
                    if recorded:
                        submission = {"request": request, "confirmation": recorded["timing"]["confirmation"]}
    response["source_evidence_status"] = evidence_status(response["source_record"]["event"]) if response["source_record"] else "unrecorded"
    if request:
        try:
            if current["payload"]["mapping"]["ordinary_fact"]:
                response["task_verification"] = _verify_state(current, token)
            elif submission:
                from .world_app_routes import TaskSubmission, TaskVerification, verify_task

                response["task_verification"] = verify_task(TaskVerification(submission=TaskSubmission.model_validate(submission)), token)
            if response.get("known_task_receipt") and not (response["task_verification"] or {}).get("recorded"):
                response["observation_status"] = "committed_unverified_exact_submission"
            target = UUID(parse_ref(request["command"]["baseline"]["subject_ref"])["object_id"])
            read = task_writeback.task_read(target, token, max_age_hours=None)
            response["current_task"] = read
            proof = response["task_verification"] or {}
            if proof.get("recorded"):
                response.setdefault("observation_status", proof["status"])
                after = request["command"]["baseline"]["event_count"] + 1
                if read["baseline"]["event_count"] > after:
                    response["observation_status"] = "later_knowledge_requires_review"
            elif not response["source_authorization_current"]:
                response.setdefault("observation_status", "source_authorization_changed")
        except GovernedError as exc:
            response["verification_error"] = {"code": exc.code, "message": "Current Task verification is unavailable or refused."}
            response["observation_status"] = "committed_unverified" if response.get("known_task_receipt") else "unverified_or_refused"
    return response
