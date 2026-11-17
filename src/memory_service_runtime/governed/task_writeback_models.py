"""Request shapes of the versioned Task writeback adapter; types only, no reads or writes."""
from __future__ import annotations

from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator

from . import world_v03_models
from .models import ActionRequest


INTERFACE_VERSION = "tkos.task-writeback/0.1"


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
