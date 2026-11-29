"""Client-side source adapters and metadata-only source tool logging."""
from datetime import datetime
import re
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from .world_app_sources_models import REFERENCE_PATTERN, Identifier, SourceModel, SourceIncrement, SourceItem
from .world_v03_models import EventRefText, ObjectRefText


class _UpstreamModel(BaseModel):
    model_config = ConfigDict(extra="ignore")


class _ChatSource(_UpstreamModel):
    kind: Literal["statement", "conversation", "meeting"]
    version: str
    quote: str
    occurredAt: str | None = None
    locator: str | None = None
    links: list[str] = Field(default_factory=list)


class _ChatProposal(_UpstreamModel):
    id: str
    taskId: UUID | None = None
    fieldKey: str | None = None
    classification: Literal["fact", "decision", "suggestion", "question"]
    after: str | list[str] | None = None
    source: _ChatSource


class _ChatRecordParams(_UpstreamModel):
    subject_refs: list[ObjectRefText] = Field(min_length=1, max_length=1)


class _ChatRecordRequest(_UpstreamModel):
    action_type: Literal["world_record_event"]
    contract_version: Literal["tkos.world/0.3"]
    params: _ChatRecordParams


class _ChatBaseline(_UpstreamModel):
    subject_ref: ObjectRefText


class _ChatCommand(_UpstreamModel):
    baseline: _ChatBaseline


class _ChatCard(_UpstreamModel):
    command: _ChatCommand | None = None


class _ChatInputSource(_UpstreamModel):
    event_ref: EventRefText
    source_version: str


class _ChatInput(_UpstreamModel):
    task_id: UUID
    source: _ChatInputSource


class _ChatPackage(_UpstreamModel):
    format: Literal["world-task-writeback-handoff/0.1"]
    scope_id: UUID
    input: _ChatInput
    card: _ChatCard


class _ChatHandoff(_UpstreamModel):
    scopeId: UUID
    stage: Literal["source", "change", "blocked"]
    proposal: _ChatProposal
    request: _ChatRecordRequest | None = None
    package: _ChatPackage | None = None


class _SampleDependencies(SourceModel):
    status: Literal["unknown", "none", "known"]
    refs: list[ObjectRefText] | None

    @model_validator(mode="after")
    def distinct_meanings(self):
        if ((self.status == "unknown" and self.refs is not None)
                or (self.status == "none" and self.refs != [])
                or (self.status == "known" and not self.refs)):
            raise ValueError("Unknown dependency coverage and verified no-dependency have different sample representations.")
        return self


class _MeetingSampleItem(SourceModel):
    item_id: Identifier
    item_version: Identifier
    reported_confirmation: Literal["direct", "proxy", "pending", "rejected"]
    dependencies: _SampleDependencies


class _MeetingSample(SourceModel):
    fixture_contract: Literal["meeting-v2-unnegotiated/sample-1"]
    source_id: Identifier
    snapshot_version: Identifier
    batch_id: Identifier
    source_ready_at: datetime | None = None
    cases: list[_MeetingSampleItem] = Field(max_length=50)


def meeting_sample_increment(value: Any) -> SourceIncrement:
    """Test fixture adapter only: no proposed v2 confirmation becomes a business permission or write."""
    try:
        sample = _MeetingSample.model_validate(value)
        items = [SourceItem(item_id=entry.item_id, item_version=entry.item_version, classification="unknown",
                            constraint="pending_contract_unverified") for entry in sample.cases]
        if not items:
            items = [SourceItem(item_id="unnegotiated-contract", item_version=sample.snapshot_version,
                                classification="unknown", constraint="pending_contract_unverified")]
        return SourceIncrement(source_id=sample.source_id, snapshot_version=sample.snapshot_version,
                               batch_id=sample.batch_id, source_ready_at=sample.source_ready_at, items=items)
    except ValidationError:
        raise ValueError("The material is not the fixed unnegotiated meeting sample contract.") from None


def chat_increment(value: Any, *, source_id: str, batch_id: str,
                   source_ready_at: datetime | None = None) -> SourceIncrement:
    """Normalize a locally read Chat handoff before any source MCP call; never execute its request/instruction."""
    try:
        handoff = _ChatHandoff.model_validate(value)
        return _chat_increment(handoff, source_id, batch_id, source_ready_at)
    except ValidationError:
        # External validation errors otherwise include the rejected input, which can be raw material.
        raise ValueError("The external record is not a supported bounded source increment.") from None


def _chat_increment(handoff, source_id, batch_id, source_ready_at):
    proposal = handoff.proposal
    source = proposal.source
    constrained = source.kind == "meeting" or handoff.stage == "blocked"
    target_ref = None
    source_event_ref = None
    if not constrained and handoff.stage == "source" and handoff.request:
        target_ref = handoff.request.params.subject_refs[0]
    elif not constrained and handoff.stage == "change":
        package = handoff.package
        if package is None or package.card.command is None or package.scope_id != handoff.scopeId:
            raise ValueError("A Chat Task package must retain its exact company and prepared Task baseline.")
        target_ref = package.card.command.baseline.subject_ref
        source_event_ref = package.input.source.event_ref
        if package.input.task_id != proposal.taskId or package.input.source.source_version != source.version:
            raise ValueError("The Chat package must retain this proposal's Task and source version.")
    if target_ref and proposal.taskId and target_ref.split("@", 1)[0] != str(proposal.taskId):
        raise ValueError("The source handoff cannot silently change the proposed Task.")
    locator = source.locator if source.locator and re.fullmatch(REFERENCE_PATTERN, source.locator) else f"chat-proposal:{proposal.id}"
    item = SourceItem(
        item_id=proposal.id, item_version=source.version,
        classification="unknown" if constrained else proposal.classification,
        target_ref=target_ref, field_key=None if constrained else proposal.fieldKey,
        value=None if constrained else proposal.after, quote=None if constrained else source.quote,
        occurred_at=None if constrained else source.occurredAt, locator=locator,
        links=[] if constrained else source.links, source_event_ref=source_event_ref,
        constraint="pending_contract_unverified" if source.kind == "meeting" else "upstream_blocked" if constrained else "none")
    return SourceIncrement(source_id=source_id, origin_scope_id=handoff.scopeId, snapshot_version=source.version, batch_id=batch_id,
                           source_ready_at=source_ready_at, items=[item])
