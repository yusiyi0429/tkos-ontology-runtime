"""Company-wide meeting materials, outside the frozen world action contract."""
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response

from . import db, list_query, world_company_context, world_read_policy
from .routes import bearer
from .world_company_context_models import CompanyContext, CompanyContextRequest


router = APIRouter(prefix="/v1/world", tags=["world-company-context-0.1"])


@router.post("/company-context", response_model=CompanyContext, response_model_exclude_unset=True)
def company_context(body: CompanyContextRequest, request: Request, response: Response,
                    token: Annotated[str, Depends(bearer)]):
    list_query.strict_query(request.query_params, set())
    with db.transaction(token) as (conn, ctx), world_read_policy.reading(conn, ctx, "world_company_context") as reading:
        result = world_company_context.build(conn, ctx, body, reading=reading)
    response.headers["Cache-Control"] = "no-store"
    return result
