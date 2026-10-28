"""Identity and reported dialogue decisions shared by the personal application adapters."""
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator

from . import db
from .errors import GovernedError


class Binding(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scope_id: UUID
    principal_id: UUID


class DialogueConfirmation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["current_dialogue"]
    decision: Literal["confirm"]
    approved_digest: str = Field(pattern="^[0-9a-f]{64}$")
    text: str = Field(min_length=1, max_length=2000)
    confirmed_at: AwareDatetime

    @field_validator("text")
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError("Retain the person's explicit decision about this one operation.")
        return value


def authorize_binding(ctx: db.AuthContext, binding: Binding):
    if ctx.principal_type != "human":
        raise GovernedError("FORBIDDEN", "Personal dialogue operations require the person's own identity.", status=403)
    if ctx.scope_id != str(binding.scope_id) or ctx.principal_id != str(binding.principal_id):
        raise GovernedError("FORBIDDEN", "The person or company differs from the prepared request.", status=403)


def current_binding(token: str) -> Binding:
    with db.transaction(token) as (_conn, ctx):
        binding = Binding(scope_id=ctx.scope_id, principal_id=ctx.principal_id)
        authorize_binding(ctx, binding)
        return binding
