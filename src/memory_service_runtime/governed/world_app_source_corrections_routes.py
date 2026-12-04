"""Reconcile source workflow metadata against immutable, already recorded world changes."""
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request

from . import list_query
from .routes import bearer
from .world_app_source_corrections import source_impact, reconcile_source
from .world_app_source_corrections_models import ReconcileSource, SourceImpact, SourceReconciliation


router = APIRouter(prefix="/v1/world-app/sources/imports", tags=["world-app-source-corrections-0.1"])


@router.get("/{import_id}/impact", response_model=SourceImpact, response_model_exclude_unset=True)
def read_source_impact(import_id: UUID, request: Request, token: Annotated[str, Depends(bearer)]):
    list_query.strict_query(request.query_params, set())
    return source_impact(str(import_id), token)


@router.post("/{import_id}/reconcile", response_model=SourceReconciliation, response_model_exclude_unset=True)
def reconcile_source_impact(import_id: UUID, body: ReconcileSource, token: Annotated[str, Depends(bearer)]):
    return reconcile_source(str(import_id), body, token)
