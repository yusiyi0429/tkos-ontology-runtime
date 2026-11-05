"""Company-wide meeting materials, outside the frozen world action contract."""
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response

from . import db, list_query, world_company_context
from .routes import bearer
from .world_company_context import CompanyContextRequest


router = APIRouter(prefix="/v1/world", tags=["world-company-context-0.1"])


@router.post("/company-context")
def company_context(body: CompanyContextRequest, request: Request, response: Response,
                    token: Annotated[str, Depends(bearer)]):
    list_query.strict_query(request.query_params, set())
    with db.transaction(token) as (conn, ctx):
        result = world_company_context.build(conn, ctx, body)
    response.headers["Cache-Control"] = "no-store"
    return result
