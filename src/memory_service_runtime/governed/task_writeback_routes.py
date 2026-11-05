"""Versioned application adapter; the frozen world action interface is unchanged."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import re
from typing import Annotated, Any, Callable, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
import psycopg
from pydantic import BaseModel, ConfigDict, Field, StrictInt, ValidationError, model_validator

from . import canon, db, readers, service, world_v03_models, world_v03_readers
from .errors import GovernedError
from .models import ActionRequest
from .routes import bearer
from .task_writeback import prepare_change
from .task_quality import inspect_task
from .world_app_sources_guards import assert_managed_task_source
from .world_app_receipt_mapping import (record_mapping_proof, matches_mapping_proof,
                                      prepare_service_decision_proof, record_service_decision_proof)


INTERFACE_VERSION = "tkos.task-writeback/0.1"
STATE_TITLE = "按会议结论更新的进展"
# 改名前已批准、尚未执行或尚未核对的卡片仍带这个标题，核对时要继续认得。
LEGACY_STATE_TITLE = "Task state from a meeting conclusion"
ADAPTER_STATE_TITLES = frozenset({STATE_TITLE, LEGACY_STATE_TITLE})
router = APIRouter(prefix="/v1/task-writeback", tags=["task-writeback-0.1"])


class SnapshotBaseline(BaseModel):
    model_config = ConfigDict(extra="forbid")
    subject_ref: world_v03_models.ObjectRefText
    object_version: Annotated[StrictInt, Field(ge=1)]
    snapshot_id: UUID | None
    event_count: Annotated[StrictInt, Field(ge=0)]


class StateComponentDelta(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1)
    type: str | None = None
    text: str | None = None
    attributes: dict[str, Any] | None = None
    scope: str | None = None
    refs: list[world_v03_models.RefText] = Field(default_factory=list)
    artifacts: list[str] = Field(default_factory=list)


class StateBlockDelta(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str | None = None
    refs: list[world_v03_models.RefText] = Field(default_factory=list)
    artifacts: list[str] = Field(default_factory=list)
    components: list[StateComponentDelta] = Field(default_factory=list)


class GuardedStateAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    interface_version: Literal[INTERFACE_VERSION]
    action: ActionRequest
    baseline: SnapshotBaseline

    @model_validator(mode="after")
    def snapshot_action(self):
        if self.action.action_type != "world_refresh_state" or self.action.contract_version != "tkos.world/0.3":
            raise ValueError("This adapter accepts only an existing world0.3 state-refresh action.")
        if self.action.params.model_dump(mode="json")["payload"].get("subject_ref") != self.baseline.subject_ref:
            raise ValueError("The snapshot subject must match its explicit baseline.")
        payload = self.action.params.payload
        world_v03_models.validate_snapshot({**payload, "blocks": {}})
        if not isinstance(payload.get("blocks", {}), dict):
            raise ValueError("Snapshot delta blocks are an object.")
        for block in payload.get("blocks", {}).values():
            if block is not None:
                StateBlockDelta.model_validate(block)
        return self


class Conclusion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event_ref: world_v03_models.EventRefText
    conclusion_id: str = Field(min_length=1, max_length=200)
    source_version: str = Field(min_length=1, max_length=200)
    classification: Literal["fact", "decision", "suggestion", "question"]
    quote: str = Field(min_length=1, max_length=20000)
    locator: str | None = Field(default=None, max_length=500)


class ComponentValues(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str | None = None
    attributes: dict[str, Any] | None = None


class ComponentChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["component"]
    block_id: str
    component_id: str
    create_type: str | None = None
    changes: ComponentValues


class DependencyChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["depends_on"]
    add: list[world_v03_models.ObjectRefText] = Field(min_length=1)


class StateChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["state"]
    block_id: Literal["current_state", "progress", "blockers", "materials"]
    value: StateBlockDelta


class PrepareChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_id: UUID
    source: Conclusion
    change: Annotated[ComponentChange | DependencyChange | StateChange, Field(discriminator="kind")]


class GuardedTaskAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    interface_version: Literal[INTERFACE_VERSION]
    baseline: SnapshotBaseline
    source: Conclusion
    action: ActionRequest
    approval_digest: str = Field(pattern="^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def one_operation(self):
        if self.action.contract_version != "tkos.world/0.3" or self.action.action_type not in {
            "world_revise_object", "world_relate", "world_refresh_state",
        }:
            raise ValueError("The application offers Task component, dependency and state changes only.")
        subject_id = world_v03_models.parse_ref(self.baseline.subject_ref)["object_id"]
        if self.action.action_type != "world_refresh_state" and (self.action.target is None or self.action.target.object_id != subject_id):
            raise ValueError("The action must target its baseline Task.")
        if self.action.action_type == "world_revise_object":
            patch = self.action.params.payload
            blocks = patch.get("blocks", {})
            if set(patch) != {"blocks"} or len(blocks) != 1:
                raise ValueError("One component change names exactly one block.")
            block = next(iter(blocks.values()))
            if not isinstance(block, dict) or set(block) != {"components"} or len(block["components"]) != 1:
                raise ValueError("One component change preserves the surrounding block.")
        elif self.action.action_type == "world_refresh_state":
            GuardedStateAction(interface_version=INTERFACE_VERSION, action=self.action, baseline=self.baseline)
        return self


class VerifyTaskChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command: GuardedTaskAction
    receipt_id: UUID | None = None
    expected_command: GuardedTaskAction | None = None


def _task_context(conn, ctx, subject_id):
    view = world_v03_readers.read_object(conn, ctx, subject_id)
    if view.get("business", {}).get("object_type") != "Task":
        raise GovernedError("INVALID_REQUEST", "This application adapter targets a Task.")
    events = world_v03_readers.events(conn, ctx, subject_id)["events"]
    state = view["records"]["latest_state"]
    business = view["business"]
    baseline = {"subject_ref": f"{subject_id}@{business['version']}",
                "object_version": business["object_version"],
                "snapshot_id": state["object_id"] if state else None, "event_count": len(events)}
    return view, events, baseline


def _source(events, source):
    event = next((item for item in events if f"event:{item['event_id']}" == source.event_ref), None)
    if event is None:
        raise GovernedError("INVALID_REQUEST", "The source event must already reference this Task in this scope.")
    if event["action"] != "world_record_event":
        raise GovernedError("INVALID_REQUEST", "Use recorded source evidence, not the timestamp of a generated audit event.")
    return event


def _service_source_status(conn, event_ref):
    result = conn.execute("SELECT gov_world_service_source_status(%s::uuid) AS status",
                          (event_ref.removeprefix("event:"),)).fetchone()["status"]
    if result is None:
        return result
    grant = conn.execute("""SELECT s.selection_id,s.selection_version,s.reviewer_id,s.maintainer_id,
            s.enabled AND s.valid_until>clock_timestamp() AND p.active AND EXISTS (
              SELECT 1 FROM gov_role_assignments a WHERE a.scope_id=s.scope_id AND a.principal_id=s.principal_id
                AND a.active AND a.valid_from<=clock_timestamp() AND (a.valid_to IS NULL OR a.valid_to>clock_timestamp())
            ) AS currently_valid FROM gov_world_source_services s
        JOIN gov_world_events e ON e.scope_id=s.scope_id AND e.principal_id=s.principal_id
        JOIN gov_principals p ON p.scope_id=s.scope_id AND p.principal_id=s.principal_id
        WHERE e.scope_id=NULLIF(current_setting('app.governed_scope_id',true),'')::uuid
          AND e.event_id=%s::uuid ORDER BY s.version DESC LIMIT 1""",
        (event_ref.removeprefix("event:"),)).fetchone()
    if grant is None or not grant["currently_valid"]:
        return {"status": "authorization_changed", "handler": {"role": "maintainer",
            "principal_id": str(grant["maintainer_id"]) if grant else None, "handoff_status": "not_notified"}}
    if result["status"] != "active":
        maintainer = result["status"] == "authorization_changed"
        return {**result, "handler": {"role": "maintainer" if maintainer else "source_reviewer",
            "principal_id": str(grant["maintainer_id"] if maintainer else grant["reviewer_id"]), "handoff_status": "not_notified"}}
    return {**result, "binding_digest": canon.digest({"selection_id": str(grant["selection_id"]),
                                                       "selection_version": grant["selection_version"]})}


def _current_service_source(conn, source, reason=None):
    result = _service_source_status(conn, source.event_ref)
    if result is None:
        return None
    if result["status"] != "active":
        raise GovernedError("SOURCE_REQUEST_CHANGED", "The shared source changed or lost its authorization; review the current evidence before this new decision.", status=409)
    digest = result["binding_digest"]
    if reason is not None and re.findall(r" \[world-service-source:([0-9a-f]{64})\]", reason) != [digest]:
        raise GovernedError("SOURCE_REQUEST_CHANGED", "The source authorization changed after this exact request was prepared.", status=409)
    return digest


def _source_precedes_field(event, refs, events):
    cited = {ref["ref"] if isinstance(ref, dict) else ref for ref in refs}
    known = [item for item in events if f"event:{item['event_id']}" in cited]
    moment = lambda value: datetime.fromisoformat(value.replace("Z", "+00:00"))
    return any(moment(item["occurred_at"]) > moment(event["occurred_at"]) for item in known)


def _baseline_check(conn, ctx, baseline):
    subject_id = world_v03_models.parse_ref(baseline.subject_ref)["object_id"]
    view, events, current = _task_context(conn, ctx, subject_id)
    if current != baseline.model_dump(mode="json"):
        raise GovernedError("VERSION_CONFLICT", "The Task, state or related events changed after preparation.")
    return view, events


def _freshness(view, events):
    by_ref = {f"event:{item['event_id']}": item for item in events if item["action"] == "world_record_event"}
    fields = []
    locations = [(f"{block['id']}/{item['id']}", item) for block in view["business"]["blocks"] for item in block["components"]]
    state = view["records"]["latest_state"]
    if state:
        for block in state["blocks"]:
            if block["value"]:
                locations.append((f"state/{block['id']}", block["value"]))
                locations.extend((f"state/{block['id']}/{item['id']}", item) for item in block["value"]["components"])
    for path, item in locations:
        evidence = [by_ref[ref["ref"]] for ref in item["refs"] if ref["ref"] in by_ref]
        fields.append({"path": path,
                           "sources": [{"event_ref": f"event:{event['event_id']}", "occurred_at": event["occurred_at"],
                                        "corrected_by": event["corrected_by"], "withdrawn_by": event["withdrawn_by"]}
                                       for event in evidence],
                           "latest_source_at": max((event["occurred_at"] for event in evidence),
                                                   key=lambda value: datetime.fromisoformat(value.replace("Z", "+00:00")), default=None),
                       "coverage": "source_linked" if evidence else "unknown"})
    return fields


@router.get("/tasks/{task_id}")
def task_read(task_id: UUID, token: Annotated[str, Depends(bearer)],
              max_age_hours: Annotated[int | None, Query(gt=0)] = None):
    with db.transaction(token) as (conn, ctx):
        view, events, baseline = _task_context(conn, ctx, str(task_id))
        freshness = _freshness(view, events)
        return {"interface_version": INTERFACE_VERSION, "task": view, "baseline": baseline, "freshness": freshness,
                "quality": inspect_task(view, freshness, events, observed_at=datetime.now(timezone.utc), max_age_hours=max_age_hours)}


@router.post("/prepare")
def prepare_task_change(body: PrepareChange, token: Annotated[str, Depends(bearer)]):
    return _prepare_task_change(body, token)


def _prepare_task_change(body: PrepareChange, token: str, *, append_fact=False, replace_fragment=None):
    with db.transaction(token) as (conn, ctx):
        view, events, baseline = _task_context(conn, ctx, str(body.task_id))
        event = _source(events, body.source)
        source_binding = _current_service_source(conn, body.source)
        if body.change.kind == "state":
            state = view["records"]["latest_state"]
            previous = next((b["value"] for b in state["blocks"] if b["id"] == body.change.block_id), None) if state else None
            patch = body.change.value.model_dump(mode="json", exclude_none=True, exclude_unset=True)
            if append_fact and "text" in patch:
                old_text = previous["text"] if previous else ""
                fragment = patch["text"]
                if replace_fragment:
                    original = replace_fragment["text"]
                    refs = {value["ref"] for value in previous["refs"]} if previous else set()
                    matches = list(re.finditer(r"(^|\n\n)" + re.escape(original) + r"(?=\n\n|$)", old_text))
                    if replace_fragment["event_ref"] not in refs or len(matches) != 1:
                        raise GovernedError("SOURCE_CORRECTION_CONFLICT", "The original ordinary fact is no longer an unambiguous current-state segment; preserve later content for review.", status=409)
                    match = matches[0]
                    patch["text"] = old_text[:match.start()] + match.group(1) + fragment + old_text[match.end():]
                else:
                    patch["text"] = "\n\n".join(value for value in (old_text, fragment) if value)
            patch["refs"] = list(dict.fromkeys([*patch.get("refs", []), body.source.event_ref]))
            for component in patch.get("components", []):
                component["refs"] = list(dict.fromkeys([*component.get("refs", []), body.source.event_ref]))
            after = _merge_block(_written_block(previous), patch)
            if append_fact and replace_fragment:
                after["refs"] = [ref for ref in after["refs"] if ref != replace_fragment["event_ref"]]
            removed_materials = []
            if append_fact and replace_fragment and body.change.block_id == "materials":
                introduced = set(replace_fragment.get("introduced_artifacts", []))
                wanted = set(body.change.value.artifacts)
                supported = set()
                for recorded in events:
                    if f"event:{recorded['event_id']}" == replace_fragment["event_ref"] or recorded["corrected_by"] or recorded["withdrawn_by"]:
                        continue
                    content = recorded["content"] or {}
                    supported.update(content.get("artifacts", []))
                    for link in introduced:
                        if link in (content.get("text") or ""):
                            supported.add(link)
                removed_materials = sorted(introduced - wanted - supported)
                after["artifacts"] = [link for link in after["artifacts"] if link not in removed_materials]
            pending = body.source.classification in {"suggestion", "question"}
            card = {"status": "pending_decision" if pending else "requires_confirmation",
                    "source": body.source.model_dump(mode="json") | {"occurred_at": event["occurred_at"]},
                    "before": _written_block(previous), "after": after, "action": None if pending else {
                        "action_type": "world_refresh_state", "contract_version": "tkos.world/0.3", "target": None,
                        "params": {"payload": {"subject_ref": baseline["subject_ref"], "title": STATE_TITLE,
                                               "as_of": datetime.now(timezone.utc).isoformat(), "payload_type": "execution_state",
                                               "source_event_refs": [body.source.event_ref], "blocks": {body.change.block_id: patch}},
                                   "declaration": {"scene": baseline["subject_ref"], "trigger": body.source.model_dump_json(),
                                                   "human_acceptance": {"required": False}}}}}
        else:
            card = prepare_change(view, body.source.model_dump(mode="json") | {"occurred_at": event["occurred_at"]},
                                  body.change.model_dump(mode="json", exclude_none=True))
        card["required_handler"] = {"role": "Task DRI or Mission DRI",
                                    "principal_id": view["business"]["attributes"].get("responsible")}
        card["baseline"] = baseline
        card["source_event"] = event
        card["prepared_at"] = datetime.now(timezone.utc).isoformat()
        if body.change.kind == "state" and append_fact:
            card["source_fragment"] = {"block_id": body.change.block_id,
                "text": body.change.value.text, "artifacts": body.change.value.artifacts,
                "introduced_artifacts": [link for link in body.change.value.artifacts if not previous or link not in previous["artifacts"]
                    or replace_fragment and link in replace_fragment.get("introduced_artifacts", [])],
                "event_ref": body.source.event_ref}
            card["removed_materials"] = removed_materials
        if event["corrected_by"] or event["withdrawn_by"]:
            card.update(status="source_superseded", reason="source_corrected_or_withdrawn", action=None)
        elif not replace_fragment and isinstance(card.get("before"), dict) and _source_precedes_field(event, card["before"].get("refs", []), events):
            card.update(status="conflict", reason="source_precedes_current_field", action=None)
        elif card.get("action") and (card.get("unchanged") or card["before"] == card["after"]):
            card.update(status="already_present", action=None)
        if card["action"]:
            # Validate the exact merged component using the same frozen model.
            if body.change.kind == "component":
                current = conn.execute("SELECT payload FROM gov_object_revisions WHERE scope_id=%s AND revision_id=%s",
                                       (ctx.scope_id, view["business"]["revision_id"])).fetchone()
                try:
                    world_v03_models.merge_revision("Task", current["payload"], card["action"]["params"]["payload"])
                except ValueError as exc:
                    raise GovernedError("INVALID_REQUEST", "The proposed Task component does not satisfy its registered schema.") from exc
            action = {**card["action"], "expected_versions": [],
                      "reason": "Meeting conclusion: " + body.source.model_dump_json()}
            if source_binding:
                action["reason"] += f" [world-service-source:{source_binding}]"
            action["idempotency_key"] = "task-writeback:" + canon.digest({"baseline": baseline, "action": action})
            action = ActionRequest.model_validate(action).model_dump(mode="json")
            if body.change.kind == "state":
                try:
                    preview = deepcopy(action)
                    preview["params"]["payload"] = _compose_snapshot(view["records"]["latest_state"], preview["params"]["payload"])
                    service.prepare_action(conn, ctx, ActionRequest.model_validate(preview))
                except GovernedError as exc:
                    if exc.code not in {"READ_ONLY_CREDENTIAL", "FORBIDDEN"}:
                        raise
                    card["status"] = "requires_authority"
                    card["authority_error"] = exc.code
                else:
                    if body.source.classification == "fact":
                        card["status"] = "ready_under_current_authority"
            command = {"interface_version": INTERFACE_VERSION, "baseline": baseline,
                       "source": body.source.model_dump(mode="json"), "action": action}
            command["approval_digest"] = canon.digest(command)
            card["command"] = command
        else:
            card["command"] = None
        return card


@router.post("/actions")
def apply_task_change(body: GuardedTaskAction, token: Annotated[str, Depends(bearer)]):
    return execute_task_change(body, token)


def execute_task_change(body: GuardedTaskAction, token: str,
                        authorize: Callable[[db.AuthContext], None] | None = None):
    action = _bound_action(body)
    if body.action.action_type == "world_refresh_state":
        return _execute_state(body, action, token, authorize)
    subject_id = world_v03_models.parse_ref(body.baseline.subject_ref)["object_id"]
    with db.transaction(token) as (conn, ctx):
        db.require_write(ctx)
        if authorize:
            authorize(ctx)

        source_proof = None

        def check():
            nonlocal source_proof
            view, events = _baseline_check(conn, ctx, body.baseline)
            source = _source(events, body.source)
            source_binding = _current_service_source(conn, body.source, body.action.reason)
            assert_managed_task_source(conn, ctx, action, body.source.event_ref, body.source.source_version,
                                       body.baseline.model_dump(mode="json"))
            if source["corrected_by"] or source["withdrawn_by"]:
                raise GovernedError("VERSION_CONFLICT", "The source was corrected or withdrawn.")
            if body.source.classification not in {"fact", "decision"}:
                raise GovernedError("INVALID_REQUEST", "A suggestion or question is still a pending decision.")
            source_proof = prepare_service_decision_proof(conn, ctx, action, body.source.event_ref, conclusion=body.source) if source_binding else None
            if body.action.action_type == "world_relate":
                previous = next((r["value"] or [] for r in view["business"]["relations"] if r["field"] == "depends_on"), [])
                params = body.action.params
                if params.field != "depends_on" or not {r["ref"] for r in previous}.issubset(set(params.refs)):
                    raise GovernedError("INVALID_REQUEST", "A dependency addition preserves all existing dependencies.")
                return
            for block_id, patch in body.action.params.payload.get("blocks", {}).items():
                block = next(item for item in view["business"]["blocks"] if item["id"] == block_id)
                for item in patch.get("components", []):
                    current = next((c for c in block["components"] if c["id"] == item.get("id")), None)
                    if current is not None and _source_precedes_field(source, current["refs"], events):
                        raise GovernedError("VERSION_CONFLICT", "An older conclusion cannot replace a later or unresolved field.")

        receipt = service.execute_action(conn, ctx, action, before_write=check)
        if not db.ACTION.get()["replayed"]:
            if source_proof is not None:
                record_service_decision_proof(conn, ctx, receipt, source_proof)
            else:
                record_mapping_proof(conn, ctx, body, receipt)
    return _after_commit(token, action, body.source, receipt, subject_id)


def _bound_action(body):
    command = body.model_dump(mode="json", exclude={"approval_digest"})
    if canon.digest(command) != body.approval_digest:
        raise GovernedError("INVALID_REQUEST", "The approved fingerprint does not match this exact operation.")
    return body.action.model_copy(update={"reason": f"{body.action.reason} [{INTERFACE_VERSION}:{body.approval_digest}]"})


@router.post("/verify")
def verify_task_change(body: VerifyTaskChange, token: Annotated[str, Depends(bearer)]):
    return verify_change(body, token)


def verify_change(body: VerifyTaskChange, token: str, authorize: Callable[[db.AuthContext], None] | None = None,
                  expected_actor_id: str | None = None, *, composed_action: ActionRequest | None = None):
    with db.transaction(token) as (conn, ctx):
        if authorize:
            authorize(ctx)
        subject_id = world_v03_models.parse_ref(body.command.baseline.subject_ref)["object_id"]
        _view, events, baseline = _task_context(conn, ctx, subject_id)
        action = composed_action or _bound_action(body.command)
        if composed_action is None and action.action_type == "world_refresh_state":
            action = _state_action(conn, ctx, body.command.baseline, action)
        digest = canon.digest(action.model_dump(mode="json", exclude_none=True))
        receipt_id = body.receipt_id
        if receipt_id is None:
            matched = conn.execute("SELECT receipt_id FROM gov_action_receipts WHERE scope_id=%s AND request_hash=%s ORDER BY recorded_at LIMIT 1",
                                   (ctx.scope_id, digest)).fetchone()
            if matched is None:
                source = _source(events, body.command.source)
                stale = baseline != body.command.baseline.model_dump(mode="json") or bool(source["corrected_by"] or source["withdrawn_by"])
                return {"interface_version": INTERFACE_VERSION, "recorded": False, "stale_baseline": stale}
            receipt_id = matched["receipt_id"]
        receipt = readers.action_receipt(conn, ctx, str(receipt_id))["receipt"]
        if expected_actor_id is not None and receipt["actor_id"] != expected_actor_id:
            raise GovernedError("RECEIPT_MISMATCH", "This application request belongs to its original person.", status=409)
        row = conn.execute("SELECT request_hash FROM gov_action_receipts WHERE scope_id=%s AND receipt_id=%s",
                           (ctx.scope_id, str(receipt_id))).fetchone()
        if row["request_hash"] != digest:
            raise GovernedError("RECEIPT_MISMATCH", "The receipt does not belong to this exact reviewed command.", status=409)
        if body.expected_command is not None:
            _match_expected_change(conn, ctx, receipt_id, body.command, body.expected_command)
        return {"recorded": True, **_readback(conn, ctx, action, body.command.source, receipt, subject_id)}


def _match_expected_change(conn, ctx, receipt_id, command, expected):
    _bound_action(expected)
    actual = command.model_dump(mode="json", exclude={"approval_digest"})
    original = expected.model_dump(mode="json", exclude={"approval_digest"})
    for value in (actual, original):
        value["action"].pop("reason")
        value["action"].pop("idempotency_key")
    if command.action.action_type == expected.action.action_type == "world_refresh_state":
        payload = original["action"]["params"]["payload"]
        declaration = original["action"]["params"].get("declaration") or {}
        if (payload["title"] in ADAPTER_STATE_TITLES and payload["payload_type"] == "execution_state"
                and payload["source_event_refs"] == [expected.source.event_ref]
                and declaration.get("scene") == expected.baseline.subject_ref
                and declaration.get("trigger") == expected.source.model_dump_json()):
            actual_payload = actual["action"]["params"]["payload"]
            actual_payload["as_of"] = payload["as_of"]
            if actual_payload["title"] in ADAPTER_STATE_TITLES:
                actual_payload["title"] = payload["title"]
    if actual != original and command.action.action_type == expected.action.action_type == "world_revise_object":
        block_id, block = next(iter(original["action"]["params"]["payload"]["blocks"].items()))
        component = block["components"][0]
        actual_block = actual["action"]["params"]["payload"]["blocks"].get(block_id)
        if actual_block and matches_mapping_proof(conn, ctx, receipt_id, command, block_id, component):
            actual_block["components"][0]["id"] = component["id"]
    if canon.digest(actual) != canon.digest(original):
        raise GovernedError("RECEIPT_MISMATCH", "The recorded operation does not match the original Task, source, baseline and field change.", status=409)


def _after_commit(token, action, source, receipt, subject_id):
    try:
        with db.transaction(token) as (conn, ctx):
            return _readback(conn, ctx, action, source, receipt, subject_id)
    except (GovernedError, psycopg.Error):
        return _result(receipt, "unavailable", None, None)


def _readback(conn, ctx, action, source, receipt, subject_id):
    view, events, _baseline = _task_context(conn, ctx, subject_id)
    source_event = _source(events, source)
    if action.action_type == "world_refresh_state":
        written = world_v03_readers.read_object(conn, ctx, str(receipt["result"]["object_id"]))
        matches = world_v03_models.validate_snapshot(action.params.payload) == world_v03_models.validate_snapshot(_snapshot_payload(written))
        readback = "verified" if matches else "mismatch"
        if matches and view["records"]["latest_state"]["object_id"] != written["object_id"]:
            readback = "verified_but_superseded"
    elif action.action_type == "world_relate":
        current = next(r["value"] or [] for r in view["business"]["relations"] if r["field"] == "depends_on")
        readback = "verified" if [r["ref"] for r in current] == action.params.refs else "mismatch"
    else:
        actual = {block["id"]: {item["id"]: item for item in (_written_block(block["value"]) or {}).get("components", [])}
                  for block in view["business"]["blocks"]}
        matches = all(actual.get(block_id, {}).get(item["id"]) == item
                      for block_id, block in action.params.payload["blocks"].items() for item in block["components"])
        readback = "verified" if matches else "mismatch"
    return {**_result(receipt, readback, view, source_event),
            "readback_checked_at": datetime.now(timezone.utc).isoformat()}


def _result(receipt, readback, view, source_event):
    state = {"lifecycle": view["records"]["lifecycle"], "pending_change": view["business"]["pending_change"],
             "plan_confirmation": view["business"]["plan_confirmation"]} if view else None
    source_status = ("superseded" if source_event["corrected_by"] or source_event["withdrawn_by"] else "active") if source_event else "unknown"
    if readback == "verified_but_superseded":
        status = "written_but_superseded"
    elif readback != "verified":
        status = "committed_unverified"
    elif source_status == "superseded":
        status = "written_source_superseded"
    elif receipt["action_type"] == "world_refresh_state":
        status = "written_unconfirmed_state"
    elif state and state["pending_change"]:
        status = "written_awaiting_governance"
    else:
        status = "written_verified"
    return {"interface_version": INTERFACE_VERSION, "receipt": db.jsonable(receipt), "readback": readback,
            "status": status, "business_state": state, "source_status": source_status}


def _written_block(value):
    if value is None:
        return None
    block = {key: value[key] for key in ("text", "artifacts")}
    block["refs"] = [ref["ref"] for ref in value["refs"]]
    block["components"] = [
        {key: item[key] for key in ("id", "type", "text", "attributes", "artifacts")} | {
            "scope": item["scope"]["ref"] if item["scope"] else None,
            "refs": [ref["ref"] for ref in item["refs"]],
        } for item in value["components"]
    ]
    return block


def _snapshot_payload(view):
    return {"subject_ref": view["subject_ref"]["ref"], "as_of": view["as_of"], "period": view["period"],
            "title": view["title"], "payload_type": view["payload_type"]["id"],
            "source_event_refs": [ref["ref"] for ref in view["source_event_refs"]],
            "blocks": {block["id"]: _written_block(block["value"]) for block in view["blocks"]}}


def _merge_block(current, patch):
    if patch is None:
        if current is not None:
            raise GovernedError("INVALID_REQUEST", "A state delta cannot silently clear an existing block.")
        return None
    if not isinstance(patch, dict) or set(patch) - {"text", "refs", "artifacts", "components"}:
        raise GovernedError("INVALID_REQUEST", "A state delta contains only registered block fields.")
    merged = deepcopy(current or {"text": "", "refs": [], "artifacts": [], "components": []})
    if "text" in patch:
        merged["text"] = patch["text"]
    for field in ("refs", "artifacts"):
        merged[field] = list(dict.fromkeys([*merged[field], *patch.get(field, [])]))
    components = {item["id"]: item for item in merged["components"]}
    for item in patch.get("components", []):
        if not item.get("id") or "removed" in item:
            raise GovernedError("INVALID_REQUEST", "State delta components require explicit IDs and do not imply deletion.")
        previous = components.get(item["id"], {})
        if previous and item.get("type", previous["type"]) != previous["type"]:
            raise GovernedError("INVALID_REQUEST", "A state component keeps its type.")
        value = {**previous, **item}
        value["attributes"] = {**previous.get("attributes", {}), **item.get("attributes", {})}
        for field in ("refs", "artifacts"):
            value[field] = list(dict.fromkeys([*previous.get(field, []), *item.get(field, [])]))
        components[item["id"]] = value
    merged["components"] = list(components.values())
    return merged


def _compose_snapshot(previous, incoming):
    if previous is None:
        return incoming
    original = _snapshot_payload(previous)
    return {**original, **{key: value for key, value in incoming.items() if key not in {"blocks", "source_event_refs"}},
            "source_event_refs": list(dict.fromkeys([*original["source_event_refs"], *incoming["source_event_refs"]])),
            "blocks": {**original["blocks"], **{key: _merge_block(original["blocks"].get(key), patch)
                                               for key, patch in incoming.get("blocks", {}).items()}}}


def _state_action(conn, ctx, baseline, original_action):
    subject_id = world_v03_models.parse_ref(baseline.subject_ref)["object_id"]
    request = original_action.model_dump(mode="json")
    # Bind the baseline to the core idempotency digest without extending the
    # frozen request model. A changed baseline under the same key is not replay.
    request["reason"] += f" [{INTERFACE_VERSION}:{canon.digest(baseline.model_dump(mode='json'))}]"
    expected = {item["object_id"]: item["expected_version"] for item in request["expected_versions"]}
    if subject_id in expected and expected[subject_id] != baseline.object_version:
        raise GovernedError("INVALID_REQUEST", "Conflicting Task object-version baselines.")
    expected[subject_id] = baseline.object_version
    request["expected_versions"] = [{"object_id": key, "expected_version": value}
                                    for key, value in sorted(expected.items())]
    try:
        action = ActionRequest.model_validate(request)
    except ValidationError as exc:
        raise GovernedError("INVALID_REQUEST", "The guarded action envelope is invalid.") from exc
    if baseline.snapshot_id is not None:
        previous = world_v03_readers.read_object(conn, ctx, str(baseline.snapshot_id))
        if previous.get("object_type") != "StateSnapshot" or previous["subject_ref"]["object_id"] != subject_id:
            raise GovernedError("INVALID_REQUEST", "The state baseline belongs to this Task.")
        envelope = action.model_dump(mode="json")
        envelope["params"]["payload"] = _compose_snapshot(previous, action.params.payload)
        action = ActionRequest.model_validate(envelope)
    return action


def _execute_state(body, bound_action, token, authorize=None, *, composed=False):
    subject_id = world_v03_models.parse_ref(body.baseline.subject_ref)["object_id"]
    source = body.source
    with db.transaction(token) as (conn, ctx):
        db.require_write(ctx)
        if authorize:
            authorize(ctx)
        action = bound_action if composed else _state_action(conn, ctx, body.baseline, bound_action)
        source_proof = None

        def check_baseline():
            nonlocal source_proof
            view, events = _baseline_check(conn, ctx, body.baseline)
            event = _source(events, source)
            source_binding = _current_service_source(conn, source, body.action.reason)
            assert_managed_task_source(conn, ctx, action, source.event_ref, source.source_version,
                                       body.baseline.model_dump(mode="json"))
            if event["corrected_by"] or event["withdrawn_by"] or source.classification not in {"fact", "decision"}:
                raise GovernedError("VERSION_CONFLICT", "The source is no longer an applicable fact or decision.")
            state = view["records"]["latest_state"]
            for block_id in body.action.params.payload.get("blocks", {}):
                current = next((b["value"] for b in state["blocks"] if b["id"] == block_id), None) if state else None
                own_service_correction = ctx.source_service is not None and event["category"] == "correction"
                if current and not own_service_correction and _source_precedes_field(event, current["refs"], events):
                    raise GovernedError("VERSION_CONFLICT", "An older conclusion cannot replace later state.")
            source_proof = prepare_service_decision_proof(conn, ctx, action, source.event_ref, conclusion=source) if source_binding else None

        receipt = service.execute_action(conn, ctx, action, before_write=check_baseline)
        if not db.ACTION.get()["replayed"]:
            record_service_decision_proof(conn, ctx, receipt, source_proof)
    return _after_commit(token, action, source, receipt, subject_id)
