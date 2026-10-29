"""Only personal notification consent and finite operational controls."""
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, Field, StrictBool, StrictInt, StrictStr, model_validator

from . import canon
from .world_app_common import Binding, DialogueConfirmation
from .world_app_sources_models import SourceModel, Fingerprint


class Empty(SourceModel):
    pass


class BindingRequest(SourceModel):
    interface_version: Literal["tkos.world-source-notifications/0.1"]
    challenge_id: UUID
    binding: Binding
    app_id: Annotated[StrictStr, Field(pattern=r"^cli_[A-Za-z0-9_]{1,100}$")]
    open_id: Annotated[StrictStr, Field(pattern=r"^ou_[A-Za-z0-9_]{1,128}$")]
    tenant_key: Annotated[StrictStr, Field(min_length=1, max_length=200)]
    purpose: Literal["personal_source_issue_notifications"]
    digest: Fingerprint

    @model_validator(mode="after")
    def exact_request(self):
        if self.digest != canon.digest(self.model_dump(mode="json", exclude={"digest"})):
            raise ValueError("Keep the exact provider-verified personal destination.")
        return self


class ConfirmBinding(SourceModel):
    request: BindingRequest
    confirmation: DialogueConfirmation

    @model_validator(mode="after")
    def same_binding(self):
        if self.confirmation.approved_digest != self.request.digest:
            raise ValueError("Confirm this exact recipient and personal notification purpose.")
        return self


class Version(SourceModel):
    expected_version: Annotated[StrictInt, Field(ge=1)]


class Enable(SourceModel):
    selection_version: Annotated[StrictInt, Field(ge=1)]


class WatchState(SourceModel):
    enabled: StrictBool = True
    issue_id: UUID | None = None
    kind: Literal["coverage_gap", "coverage_unknown", "needs_person"] | None = None
    pending_basis: Literal["source", "run"] | None = None
    problem_since: AwareDatetime | None = None
    last_observation_at: AwareDatetime | None = None
    last_run_id: UUID | None = None
    phase: Literal["idle", "open", "recovered", "suppressed"] = "idle"
    delivery_state: Literal["idle", "queued", "sending", "delivered", "retryable", "delivery_unknown", "blocked"] = "idle"
    message_id: Annotated[StrictStr, Field(pattern=r"^om_[A-Za-z0-9_]{1,128}$")] | None = None
    send_key: UUID | None = None
    intended_phase: Literal["open", "recovered"] | None = None
    intended_text: Annotated[StrictStr, Field(max_length=2000)] | None = None
    sent_phase: Literal["open", "recovered"] | None = None
    error_code: Annotated[StrictStr, Field(pattern=r"^[a-z_]{1,100}$")] | None = None
    checked_at: AwareDatetime | None = None
