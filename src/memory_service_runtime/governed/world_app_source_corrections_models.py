"""Source-impact reconciliation carries metadata, never source bodies or business approval."""
from typing import Annotated

from pydantic import Field, StrictInt

from .world_app_sources_models import SourceModel, Fingerprint


class ReconcileSource(SourceModel):
    expected_version: Annotated[StrictInt, Field(ge=1)]
    change_digest: Fingerprint
