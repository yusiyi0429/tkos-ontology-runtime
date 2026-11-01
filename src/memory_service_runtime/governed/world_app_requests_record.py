"""Recover ordinary facts with the original core command, without governance confirmation."""
from datetime import datetime
from typing import Literal
from uuid import UUID

import psycopg
from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import canon, db, readers, service, world_v03_readers
from .errors import GovernedError
from .models import ActionRequest
from .world_app_common import Binding, authorize_binding
from .world_app_sources_guards import assert_managed_record_source


INTERFACE_VERSION = "tkos.world-app-record/0.1"


class RecordCommand(ActionRequest):
    @model_validator(mode="after")
    def ordinary_record_only(self):
        if self.action_type != "world_record_event" or self.contract_version != "tkos.world/0.3" or self.target is not None:
            raise ValueError("Only the original world0.3 ordinary record command is accepted.")
        if self.expected_versions:
            raise ValueError("Ordinary record references are immutable; the original expected_versions must be empty.")
        return self


class SourceEventState(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event_id: UUID
    corrected_by: list[UUID]
    withdrawn_by: list[UUID]


class RecordRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    interface_version: Literal[INTERFACE_VERSION]
    binding: Binding
    command: RecordCommand
    source_events: list[SourceEventState]
    digest: str = Field(pattern="^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def exact_original_command(self):
        if self.digest != canon.digest(self.model_dump(mode="json", exclude={"digest"})):
            raise ValueError("The original record command and its person/company binding must remain exact.")
        return self


class RecordSubmission(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request: RecordRequest


def command_hash(command):
    return canon.digest(command.model_dump(mode="json", exclude_none=True))


def _receipt(conn, ctx, command):
    row = conn.execute("SELECT * FROM gov_action_receipts WHERE scope_id=%s AND principal_id=%s AND idempotency_key=%s",
                       (ctx.scope_id, ctx.principal_id, command.idempotency_key)).fetchone()
    if row and (row["request_hash"] != command_hash(command) or row["action_type"] != "world_record_event"):
        raise GovernedError("IDEMPOTENCY_CONFLICT")
    return row


def _source_events(conn, ctx, command):
    ids = {ref.removeprefix("event:") for ref in command.params.content.refs if ref.startswith("event:")}
    if command.params.supersedes_event_id:
        ids.add(command.params.supersedes_event_id)
    rows = world_v03_readers.event_rows(conn, ctx, "e.event_id=ANY(%s::uuid[])", [sorted(ids)], about=None)
    views = world_v03_readers.event_views(conn, ctx, rows)
    if {event["event_id"] for event in views} != ids:
        raise GovernedError("NOT_FOUND", "A cited source event is unavailable in this company.")
    return [{key: event[key] for key in ("event_id", "corrected_by", "withdrawn_by")}
            for event in sorted(views, key=lambda event: event["event_id"])]


def bind_record(conn, ctx, command):
    binding = Binding(scope_id=ctx.scope_id, principal_id=ctx.principal_id)
    authorize_binding(ctx, binding)
    if _receipt(conn, ctx, command) is None:
        service.prepare_action(conn, ctx, command)
    value = {"interface_version": INTERFACE_VERSION, "binding": binding.model_dump(mode="json"),
             "command": command.model_dump(mode="json"), "source_events": _source_events(conn, ctx, command)}
    return RecordRequest.model_validate({**value, "digest": canon.digest(value)})


def readback_record(conn, ctx, command, row):
    proof = readers.action_receipt(conn, ctx, str(row["receipt_id"]))["receipt"]
    events = world_v03_readers.event_views(conn, ctx, world_v03_readers.event_rows(
        conn, ctx, "e.event_id=%s::uuid", [proof["result"]["event_id"]], about=None))
    event = next(iter(events), None)
    matches = event is not None and event["action_id"] == proof["receipt_id"] and event["action"] == "world_record_event"
    if matches:
        content = {**event["content"], "refs": [ref["ref"] for ref in event["content"]["refs"]]}
        matches = (event["principal"]["principal_id"] == proof["actor_id"] == ctx.principal_id
                   and [ref["ref"] for ref in event["subject_refs"]] == command.params.subject_refs
                   and content == command.params.content.model_dump(mode="json")
                   and datetime.fromisoformat(event["occurred_at"].replace("Z", "+00:00"))
                   == datetime.fromisoformat(command.params.occurred_at.replace("Z", "+00:00")))
    sources = _source_events(conn, ctx, command)
    cited_ids = {ref.removeprefix("event:") for ref in command.params.content.refs if ref.startswith("event:")}
    evidence = [source for source in sources if source["event_id"] in cited_ids]
    # 更正目标仍用于未提交并发检查，但被本次成功更正不等于新记录的证据失效。
    source_status = "superseded" if any(source["corrected_by"] or source["withdrawn_by"] for source in evidence) else "active" if evidence else "not_cited"
    record_status = "superseded" if event and (event["corrected_by"] or event["withdrawn_by"]) else "active"
    status = "recorded_but_superseded" if record_status == "superseded" else "recorded_source_superseded" if source_status == "superseded" else "recorded_unconfirmed"
    return {"receipt": proof, "event": event, "readback": "verified" if matches else "mismatch",
            "status": status if matches else "committed_unverified", "formality": "unconfirmed_fact",
            "record_status": record_status, "source_status": source_status, "source_events": sources}


def verify_record(submission, token):
    request = submission.request
    with db.transaction(token) as (conn, ctx):
        authorize_binding(ctx, request.binding)
        row = _receipt(conn, ctx, request.command)
        if row is not None:
            return {"recorded": True, **readback_record(conn, ctx, request.command, row)}
        current = _source_events(conn, ctx, request.command)
        return {"recorded": False, "stale_baseline": current != [source.model_dump(mode="json") for source in request.source_events],
                "status": "not_recorded", "source_events": current}


def submit_record(submission, token):
    request = submission.request
    with db.transaction(token) as (conn, ctx):
        authorize_binding(ctx, request.binding)

        def source_check():
            assert_managed_record_source(conn, ctx, request.command)
            if _source_events(conn, ctx, request.command) != [source.model_dump(mode="json") for source in request.source_events]:
                raise GovernedError("VERSION_CONFLICT", "The cited source validity changed; review the exact record again.")

        # Keep reason, params and key unchanged so legacy /v1/actions receipts remain discoverable.
        receipt = service.execute_action(conn, ctx, request.command, before_write=source_check)
    try:
        with db.transaction(token) as (conn, ctx):
            authorize_binding(ctx, request.binding)
            row = _receipt(conn, ctx, request.command)
            return readback_record(conn, ctx, request.command, row)
    except (GovernedError, psycopg.Error):
        return {"receipt": receipt, "readback": "unavailable", "status": "committed_unverified", "formality": "unconfirmed_fact"}
