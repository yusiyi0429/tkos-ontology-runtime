"""Bounded personal notification controls; provider callback never activates a binding."""
from typing import Annotated
from urllib.parse import parse_qsl
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from starlette.responses import HTMLResponse

from . import list_query
from .routes import bearer
from .world_app_source_notifications_models import Empty, ConfirmBinding, Version, Enable
from . import world_app_source_notifications as notifications


PREFIX = "/v1/world-app/source-notifications"
CALLBACK = f"{PREFIX}/oauth/callback"
router = APIRouter(prefix=PREFIX,tags=["world-source-notifications-0.1"])


class RedactOAuthQuery:
    """Uvicorn and app request logs must never retain the one-use OAuth query."""
    def __init__(self,app):
        self.app = app

    async def __call__(self,scope,receive,send):
        if scope["type"] != "http" or scope["path"] != CALLBACK:
            return await self.app(scope,receive,send)
        scope["source_notification_oauth_query"] = scope.get("query_string",b"")
        scope["query_string"] = b""
        try:
            await self.app(scope,receive,send)
        finally:
            scope.pop("source_notification_oauth_query",None)


@router.get("/connection")
def connection(request:Request,token:Annotated[str,Depends(bearer)]):
    list_query.strict_query(request.query_params,set())
    return notifications.connection(token)


@router.post("/bindings/prepare")
def prepare_binding(body:Empty,token:Annotated[str,Depends(bearer)]):
    return notifications.prepare_binding(token)


@router.get("/bindings/challenges/{challenge_id}")
def challenge(challenge_id:UUID,request:Request,token:Annotated[str,Depends(bearer)]):
    list_query.strict_query(request.query_params,set())
    return notifications.read_challenge(token,str(challenge_id))


@router.post("/bindings")
def confirm_binding(body:ConfirmBinding,token:Annotated[str,Depends(bearer)]):
    return notifications.confirm_binding(token,body)


@router.post("/bindings/revoke")
def revoke_binding(body:Version,token:Annotated[str,Depends(bearer)]):
    return notifications.revoke_binding(token,body.expected_version)


@router.get("/oauth/callback")
def oauth_callback(request:Request):
    from starlette.datastructures import QueryParams

    query = QueryParams(parse_qsl(request.scope.get("source_notification_oauth_query",b"").decode("utf-8",errors="replace"),keep_blank_values=True))
    list_query.strict_query(query,{"state","code","error","error_description"})
    verified = notifications.complete_oauth(query.get("state"),query.get("code"),denied=query.get("error") is not None)
    return HTMLResponse("飞书身份已核验，请返回 world 查看并确认具体提醒绑定。" if verified else "飞书身份未完成核验，请返回 world 重新发起。",
        headers={"Cache-Control":"no-store","Referrer-Policy":"no-referrer","Content-Security-Policy":"default-src 'none'","X-Frame-Options":"DENY"})


@router.get("/watches")
def watches(request:Request,token:Annotated[str,Depends(bearer)]):
    list_query.strict_query(request.query_params,set())
    return notifications.list_watches(token)


@router.get("/selections/{selection_id}")
def read_watch(selection_id:UUID,request:Request,token:Annotated[str,Depends(bearer)]):
    list_query.strict_query(request.query_params,set())
    return notifications.read_watch(token,str(selection_id))


@router.post("/selections/{selection_id}/enable")
def enable(selection_id:UUID,body:Enable,token:Annotated[str,Depends(bearer)]):
    return notifications.enable(token,str(selection_id),body.selection_version)


@router.post("/selections/{selection_id}/disable")
def disable(selection_id:UUID,body:Version,token:Annotated[str,Depends(bearer)]):
    return notifications.control_watch(token,str(selection_id),body.expected_version,"disable")


@router.post("/selections/{selection_id}/evaluate")
def evaluate(selection_id:UUID,body:Version,token:Annotated[str,Depends(bearer)]):
    return notifications.control_watch(token,str(selection_id),body.expected_version,"evaluate")


@router.post("/selections/{selection_id}/retry")
def retry(selection_id:UUID,body:Version,token:Annotated[str,Depends(bearer)]):
    return notifications.control_watch(token,str(selection_id),body.expected_version,"retry")
