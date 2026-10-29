"""Read original phase evidence without manufacturing an earlier measurement from today's query."""
from datetime import datetime

from psycopg.types.json import Jsonb

from . import canon, readers, task_writeback_routes as writeback, world_app_requests as work_items
from .errors import GovernedError
from .world_app_routes import TaskSubmission, _execution_command


def _at(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")) if isinstance(value, str) else value


def _point(value, basis):
    return {"at": _at(value).isoformat() if value else None, "basis": basis if value else "unknown"}


def _actionable(reason, handler):
    return (reason and isinstance(reason.get("message"), str) and bool(reason["message"].strip())
            and bool(reason.get("code") or reason.get("reason"))
            and handler and isinstance(handler.get("role"), str) and bool(handler["role"].strip()))


def _saved_pending(conn, ctx, reference):
    if not reference:
        return False
    try:
        work_items.get(conn, ctx, reference["item_id"])
    except GovernedError as exc:
        if exc.code != "NOT_FOUND":
            raise
        return False
    return True


def _span(start, end):
    if not start or not end:
        return {"seconds": None, "basis": "unknown_endpoint"}
    seconds = (_at(end) - _at(start)).total_seconds()
    return {"seconds": round(seconds, 3) if seconds >= 0 else None,
            "basis": "recorded_endpoints" if seconds >= 0 else "inconsistent_clock_order"}


def _target(start, end, outcome, seconds, now):
    result = {"target_seconds": seconds, "scope": "three_person_pilot_target", "production_sla": False,
              "outcome": outcome if end else None, "within_target": None, **_span(start, end)}
    if not start or (_at(start) > now) or (end and _at(end) > now) or (end and result["seconds"] is None):
        return {**result, "status": "unmeasured"}
    elapsed = result["seconds"] if end else (now - _at(start)).total_seconds()
    return {**result, "elapsed_seconds": round(elapsed, 3), "within_target": elapsed <= seconds if end or elapsed > seconds else None,
            "status": "overdue" if elapsed > seconds else outcome if end else "pending"}


def _execution_hash(conn, ctx, submission):
    command = _execution_command(TaskSubmission.model_validate(submission))
    action = writeback._bound_action(command)
    if action.action_type == "world_refresh_state":
        action = writeback._state_action(conn, ctx, command.baseline, action)
    return canon.digest(action.model_dump(mode="json", exclude_none=True))


def import_timing(conn, ctx, current, now, *, work_item=None):
    history = conn.execute("""SELECT * FROM gov_world_app_source_imports
        WHERE scope_id=%s AND principal_id=%s AND import_id=%s ORDER BY version""",
        (ctx.scope_id, ctx.principal_id, current["import_id"])).fetchall()
    original, payload = history[0], current["payload"]
    request = work_item["payload"]["request"] if work_item else payload.get("task_request")
    digest = request["digest"] if request else None
    key = request["command"]["action"]["idempotency_key"] if work_item else current["managed_action_key"]
    receipt_row = conn.execute("""SELECT * FROM gov_action_receipts
        WHERE scope_id=%s AND principal_id=%s AND idempotency_key=%s""",
        (ctx.scope_id, ctx.principal_id, key)).fetchone() if key else None
    receipt = readers.action_receipt(conn, ctx, str(receipt_row["receipt_id"]))["receipt"] if receipt_row else None
    ordinary = not work_item and payload.get("mapping", {}).get("ordinary_fact") is True
    received = _point(original["payload"].get("received_at") or original["created_at"],
                      "server_receive" if original["payload"].get("received_at") else "first_persisted_import")
    ready = _point(original["payload"].get("source_ready_at") if work_item is None else None, "reported_provider_version_ready")
    if work_item:
        received = _point(None, "unknown")
    candidate, qualified, readbacks, confirmations, starts, blocks = None, [], [], [], [], []
    verification_submission = None
    for row in history:
        entry = row["payload"]
        source_request = entry.get("task_request")
        pending = entry.get("pending")
        handler = entry.get("handler")
        stamp = entry.get("candidate_ready_at") or row["recorded_at"]
        point = _point(stamp, "server_candidate_ready" if entry.get("candidate_ready_at") else "first_persisted_candidate")
        if work_item is None and row["status"] in {"pending", "blocked"} and _actionable(pending, handler) and entry.get("work_item"):
            if _saved_pending(conn, ctx, entry["work_item"]):
                candidate = candidate or point
                qualified.append((_at(stamp), "blocked", {**pending, "handler": handler}))
        if work_item is None and source_request and source_request["digest"] == digest and row["status"] == "task_prepared":
            candidate = candidate or point
            decision = {"code": "PERSONAL_DECISION_REQUIRED",
                    "message": "准确字段请求已准备，等待当前有权本人逐项决定。", "handler": handler,
                    "work_item": entry.get("work_item"), "required_authority": entry.get("required_authority")}
            if not ordinary and _actionable(decision, handler) and _saved_pending(conn, ctx, entry.get("work_item")):
                qualified.append((_at(stamp), "blocked", decision))
        observation = entry.get("execution_timing")
        if observation and observation["request_digest"] == digest and observation["action_key"] == key:
            confirmations.append((_at(observation["submission_started_at"]), observation["confirmation"]["confirmed_at"],
                                  "reported_current_dialogue"))
            starts.append(_at(observation["submission_started_at"]))
            if receipt_row is None or observation["execution_hash"] == receipt_row["request_hash"]:
                verification_submission = {"request": request, "confirmation": observation["confirmation"]}
            if _actionable(observation.get("blocked"), (observation.get("blocked") or {}).get("handler")):
                blocks.append((_at(observation["blocked_at"]), observation["blocked"]))
            if (receipt_row and observation["execution_hash"] == receipt_row["request_hash"]
                    and observation.get("receipt_id") == receipt["receipt_id"] and observation.get("readback_at")):
                readbacks.append((_at(observation["readback_at"]), "actual_independent_readback"))
        result = entry.get("result") or {}
        if (receipt and result.get("receipt", {}).get("receipt_id") == receipt["receipt_id"]
                and result.get("readback") in {"verified", "verified_but_superseded"}):
            readbacks.append((_at(result.get("readback_checked_at") or row["recorded_at"]),
                              "actual_independent_readback" if result.get("readback_checked_at") else "first_persisted_verification"))
        card = entry.get("card") or {}
        if work_item is None and entry.get("meaning") == "already_present" and card.get("status") == "already_present":
            qualified.append((_at(card["prepared_at"]), "success", None))
    if request:
        work_history = conn.execute("""SELECT * FROM gov_world_app_work_items
            WHERE scope_id=%s AND principal_id=%s AND payload->'request'->>'digest'=%s
              AND (%s::uuid IS NULL OR item_id=%s::uuid)
            ORDER BY recorded_at,item_id,version""", (ctx.scope_id, ctx.principal_id, digest,
                work_item["item_id"] if work_item else None, work_item["item_id"] if work_item else None)).fetchall()
        for row in work_history:
            entry, submission = row["payload"], row["payload"].get("submission")
            if work_item and entry.get("request") == request and candidate is None:
                candidate = _point(row["recorded_at"], "first_persisted_linked_request")
            if entry.get("request") != request or not submission or submission["request"] != request:
                continue
            confirmations.append((row["recorded_at"], submission["confirmation"]["confirmed_at"], "reported_current_dialogue"))
            if entry.get("submission_started_at"):
                starts.append(_at(entry["submission_started_at"]))
            error = entry.get("last_error")
            if _actionable(error, {"role": "current_person"}):
                blocks.append((row["recorded_at"], {**error, "handler": {"role": "current_person", "principal_id": ctx.principal_id}}))
            proof = entry.get("result") or entry.get("verification") or {}
            if (receipt and proof.get("receipt", {}).get("receipt_id") == receipt["receipt_id"]
                    and proof.get("readback") in {"verified", "verified_but_superseded"}):
                try:
                    matches = _execution_hash(conn, ctx, submission) == receipt_row["request_hash"]
                except (GovernedError, ValueError):
                    matches = False
                if matches:
                    verification_submission = submission
                    readbacks.append((_at(proof.get("readback_checked_at") or entry["result_checked_at"]),
                        "actual_independent_readback" if proof.get("readback_checked_at") else "first_persisted_verification"))
    confirmed = _point(min(confirmations, key=lambda item: item[0])[1] if confirmations else None, "reported_current_dialogue")
    submitted = _point(receipt["recorded_at"] if receipt else None, "core_business_receipt")
    checked = _point(min(readbacks, key=lambda item: item[0])[0] if readbacks else None,
                     min(readbacks, key=lambda item: item[0])[1] if readbacks else "unknown")
    started = _point(min(starts) if starts else None, "first_authorized_submission_attempt")
    candidate = candidate or _point(None, "unknown")
    if checked["at"]:
        qualified.append((_at(checked["at"]), "success", None))
    resolution = min(qualified, key=lambda item: item[0]) if qualified else None
    response = (_at(checked["at"]), "success", None) if checked["at"] else (
        (min(blocks, key=lambda item: item[0])[0], "blocked", min(blocks, key=lambda item: item[0])[1]) if blocks else None)
    run = conn.execute("""SELECT run_id,payload FROM gov_world_app_source_runs
        WHERE scope_id=%s AND principal_id=%s AND selection_id=%s AND selection_version=%s
          AND payload->'import_ids' @> %s ORDER BY recorded_at,run_id LIMIT 1""",
        (ctx.scope_id, ctx.principal_id, current["selection_id"], current["selection_version"], Jsonb([str(current["import_id"])]))).fetchone() if work_item is None else None
    waited = conn.execute("""SELECT min((payload->>'observed_at')::timestamptz) AS at FROM gov_world_app_source_runs
        WHERE scope_id=%s AND principal_id=%s AND selection_id=%s AND selection_version=%s AND payload->'pending' @> %s
          AND (payload->>'observed_at')::timestamptz <= %s::timestamptz""",
        (ctx.scope_id, ctx.principal_id, current["selection_id"], current["selection_version"],
         Jsonb([{"item_id": current["source_item_id"], "item_version": current["source_version"], "reason": "extraction_pending"}]),
         run["payload"]["started_at"])).fetchone()["at"] if run else None
    pilot_placement = (_target(ready["at"], resolution[0] if resolution else None,
        resolution[1] if resolution else None, 300, now) if work_item or current["status"] != "empty" else
        {"status": "not_required", "target_seconds": 300, "production_sla": False})
    return {"import_id": str(current["import_id"]), "selection_id": str(current["selection_id"]),
        "work_item_id": str(work_item["item_id"]) if work_item else None,
        "_request": request, "_verification_submission": verification_submission,
        "request_digest": digest, "action_key": key, "source_item_id": current["source_item_id"],
        "source_version": request["command"]["source"]["source_version"] if work_item else current["source_version"],
        "field_key": (payload.get("item") or {}).get("field_key"),
        "reported_fact_at": (payload.get("item") or {}).get("occurred_at") if work_item is None else None, "receipt": receipt,
        "sync_observed_through": run["payload"]["observed_at"] if run else None,
        "times": {"source_ready": ready, "received": received, "candidate_ready": candidate,
                  "human_confirmation": confirmed, "submission_started": started, "submitted": submitted, "independent_readback": checked},
        "durations": {"provider_preparation": {"seconds": None, "basis": "source_request_start_not_recorded"},
            "source_ready_to_receive": {**_span(ready["at"], received["at"]),
                "meaning": "包含本机发现、提炼、排队、离线与传递，现有证据不足以逐项归因。"},
            "reported_run": {**(_span(run["payload"]["started_at"], run["payload"]["finished_at"]) if run else _span(None, None)),
                "basis": "reported_whole_run_interval" if run else "unknown", "run_id": str(run["run_id"]) if run else None},
            "awaiting_local_extraction": {**(_span(waited, run["payload"]["started_at"]) if waited else
                {"seconds": None, "basis": "no_extraction_wait_reported" if run else "unknown"}),
                "meaning": "同一条目版本首次在运行回执中等待原来源 Agent 提炼，到送出它的运行开始；更早的发现延迟不计入。"},
            "machine_prepare": _span(received["at"], candidate["at"]),
            "human_decision": _span(candidate["at"], confirmed["at"]),
            "confirmation_to_submit": _span(confirmed["at"], submitted["at"]),
            "machine_submit": _span(started["at"], submitted["at"]), "independent_readback": _span(submitted["at"], checked["at"])},
        "pilot": {"placement_or_actionable_pending": pilot_placement,
            "confirmation_to_readback_or_blocked": {"status": "not_required", "production_sla": False, "target_seconds": 60}
                if ordinary or (work_item is None and (current["status"] == "empty" or payload.get("meaning") == "already_present")) else
                _target(confirmed["at"], response[0] if response else None, response[1] if response else None, 60, now)},
        "first_actionable_pending": resolution[2] if resolution and resolution[1] == "blocked" else None,
        "execution_blocked": min(blocks, key=lambda item: item[0])[1] if blocks else None,
        "measurement_note": "只有原请求的已保存阶段证据计入历史耗时；今天的查询核验不补造过去读回。本人确认是转述对话证据。"}
