"""Public metadata-first source contracts; raw materials are never an import DTO."""
from typing import Annotated, Literal
from urllib.parse import parse_qs, urlsplit
from datetime import timezone
import re
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictInt, StrictStr, field_validator, model_validator
from tkos_world_mcp.source_logging import IDENTIFIER_PATTERN

from . import canon
from .world_app_common import Binding, DialogueConfirmation
from .world_v03_models import EventRefText, ObjectRefText


INTERFACE_VERSION = "tkos.world-app-sources/0.1"
Identifier = Annotated[StrictStr, Field(pattern=IDENTIFIER_PATTERN, max_length=200)]
Fingerprint = Annotated[StrictStr, Field(pattern="^[0-9a-f]{64}$")]
REFERENCE_PATTERN = r"^[a-z][a-z0-9+.-]*:[A-Za-z0-9._:/@%+~#?&=,-]+$"


def safe_link(value: str) -> str:
    if not re.fullmatch(r"[\x21-\x7e]+", value):
        raise ValueError("Use a canonical encoded URL, not whitespace or source body text.")
    parsed = urlsplit(value)
    if parsed.scheme not in {"https", "http"} or not parsed.hostname or parsed.username is not None or parsed.password is not None:
        raise ValueError("Use a canonical source link without embedded credentials.")
    keys = {key.lower() for key in parse_qs(parsed.query)}
    if keys & {"access_token", "refresh_token", "token", "authorization", "password", "secret", "signature", "sig", "key"} or any(
            key.startswith("x-amz-") for key in keys):
        raise ValueError("Use the canonical material reference rather than a credential-bearing download URL.")
    return value


def safe_reference(value: str) -> str:
    if value.startswith(("https://", "http://")):
        return safe_link(value)
    if not re.fullmatch(REFERENCE_PATTERN, value):
        raise ValueError("Use a canonical provider reference, not source body text.")
    return value


class SourceModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class SourceDescriptor(SourceModel):
    adapter: Literal["work-increment/0.1", "chat-task-handoff/0.1", "tianshu-meeting-v2.sample"]
    source_id: Identifier
    locator: StrictStr = Field(min_length=1, max_length=2000)
    instance: Literal["mvp", "demo", "formal", "preview", "tk"] | None = None

    @field_validator("locator")
    @classmethod
    def reference_without_credentials(cls, value):
        return safe_reference(value)

    @model_validator(mode="after")
    def instance_belongs_to_tianshu(self):
        if self.instance is not None and self.adapter != "tianshu-meeting-v2.sample":
            raise ValueError("A Tianshu instance is declared only for its source adapter.")
        return self


class PermissionEvidence(SourceModel):
    kind: Literal["own_material", "source_owner_approval", "provider_grant"]
    reference: StrictStr = Field(min_length=1, max_length=500)

    @field_validator("reference")
    @classmethod
    def metadata_reference(cls, value):
        return safe_reference(value)


class SourceChoice(SourceModel):
    source: SourceDescriptor
    version_scope: Literal["selected_snapshot", "authorized_increments"]
    selected_snapshot: Identifier | None = None
    target_task_ids: list[UUID] = Field(default_factory=list, max_length=50)
    audience: Literal["current_scope_members"]
    read_evidence: PermissionEvidence | None = None
    transfer_evidence: PermissionEvidence | None = None

    @model_validator(mode="after")
    def exact_selection(self):
        if self.version_scope == "selected_snapshot" and self.selected_snapshot is None:
            raise ValueError("An exact snapshot selection names the selected source version.")
        if len(set(self.target_task_ids)) != len(self.target_task_ids):
            raise ValueError("Each selected Task is listed once.")
        return self


class SourceChoiceRequest(SourceModel):
    interface_version: Literal[INTERFACE_VERSION]
    binding: Binding
    choice: SourceChoice
    request_key: StrictStr = Field(min_length=16, max_length=128)
    digest: Fingerprint

    @model_validator(mode="after")
    def exact_request(self):
        if self.digest != canon.digest(self.model_dump(mode="json", exclude={"digest"})):
            raise ValueError("The source, destination, targets and permission references retain their exact digest.")
        return self


class PrepareSourceChoice(SourceModel):
    choice: SourceChoice


class SourceChoiceSubmission(SourceModel):
    request: SourceChoiceRequest
    confirmation: DialogueConfirmation

    @model_validator(mode="after")
    def same_choice(self):
        if self.confirmation.approved_digest != self.request.digest:
            raise ValueError("The decision must name this exact source choice.")
        return self


class SourceItem(SourceModel):
    item_id: Identifier
    item_version: Identifier
    classification: Literal["fact", "decision", "suggestion", "question", "unknown"]
    target_ref: ObjectRefText | None = None
    field_key: StrictStr | None = Field(default=None, min_length=1, max_length=300)
    value: Annotated[StrictStr, Field(max_length=4000)] | list[Annotated[StrictStr, Field(max_length=2048)]] | None = None
    quote: StrictStr | None = Field(default=None, min_length=1, max_length=2000)
    occurred_at: AwareDatetime | None = None
    locator: StrictStr | None = Field(default=None, max_length=500)
    links: list[Annotated[StrictStr, Field(max_length=2048)]] = Field(default_factory=list, max_length=20)
    source_event_ref: EventRefText | None = None
    constraint: Literal["none", "upstream_blocked", "pending_contract_unverified"] = "none"

    @field_validator("occurred_at")
    @classmethod
    def factual_utc(cls, value):
        return value.astimezone(timezone.utc) if value is not None else None

    @field_validator("links")
    @classmethod
    def canonical_links(cls, values):
        return [safe_link(value) for value in values]

    @field_validator("value")
    @classmethod
    def bounded_values(cls, value):
        if isinstance(value, list) and len(value) > 50:
            raise ValueError("An increment names at most fifty links or dependency references.")
        if isinstance(value, list):
            for entry in value:
                if entry.startswith(("https://", "http://")):
                    safe_link(entry)
        return value

    @field_validator("locator")
    @classmethod
    def canonical_locator(cls, value):
        return safe_reference(value) if value is not None else None


class SourceIncrement(SourceModel):
    format: Literal["world-source-increment/0.1"] = "world-source-increment/0.1"
    source_id: Identifier
    origin_scope_id: UUID | None = None
    snapshot_version: Identifier
    batch_id: Identifier
    source_ready_at: AwareDatetime | None = None
    items: list[SourceItem] = Field(max_length=50)

    @field_validator("source_ready_at")
    @classmethod
    def ready_utc(cls, value):
        return value.astimezone(timezone.utc) if value is not None else None

    @model_validator(mode="after")
    def distinct_items(self):
        keys = [(item.item_id, item.item_version) for item in self.items]
        if len(set(keys)) != len(keys):
            raise ValueError("A source increment contains each exact item version once.")
        return self


class ImportSource(SourceModel):
    selection_version: Annotated[StrictInt, Field(ge=1)]
    increment: SourceIncrement


class SourceVersion(SourceModel):
    expected_version: Annotated[StrictInt, Field(ge=1)]
