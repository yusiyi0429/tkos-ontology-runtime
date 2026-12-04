"""Bounded personal notification controls; provider callback never activates a binding."""
from typing import Annotated
from urllib.parse import parse_qsl
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from starlette.responses import HTMLResponse

from . import list_query
from .routes import bearer
from .world_app_source_notifications_models import (Empty, ConfirmBinding, Version, Enable, SourceNoticeBindingResult,
    SourceNoticeChallenge, SourceNoticeChallengeRead, SourceNoticeConnection, SourceNoticeWatchControl,
    SourceNoticeWatchList, SourceNoticeWatchRead, SourceNoticeWatchResult)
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


@router.get("/connection",response_model=SourceNoticeConnection,response_model_exclude_unset=True)
def connection(request:Request,token:Annotated[str,Depends(bearer)]):
    list_query.strict_query(request.query_params,set())
    return notifications.connection(token)


@router.post("/bindings/prepare",response_model=SourceNoticeChallenge,response_model_exclude_unset=True)
def prepare_binding(body:Empty,token:Annotated[str,Depends(bearer)]):
    return notifications.prepare_binding(token)


@router.get("/bindings/challenges/{challenge_id}",response_model=SourceNoticeChallengeRead,response_model_exclude_unset=True)
def challenge(challenge_id:UUID,request:Request,token:Annotated[str,Depends(bearer)]):
    list_query.strict_query(request.query_params,set())
    return notifications.read_challenge(token,str(challenge_id))


@router.post("/bindings",response_model=SourceNoticeBindingResult,response_model_exclude_unset=True)
def confirm_binding(body:ConfirmBinding,token:Annotated[str,Depends(bearer)]):
    return notifications.confirm_binding(token,body)


@router.post("/bindings/revoke",response_model=SourceNoticeBindingResult,response_model_exclude_unset=True)
def revoke_binding(body:Version,token:Annotated[str,Depends(bearer)]):
    return notifications.revoke_binding(token,body.expected_version)


@router.get("/oauth/callback",response_class=HTMLResponse)
def oauth_callback(request:Request):
    from starlette.datastructures import QueryParams

    query = QueryParams(parse_qsl(request.scope.get("source_notification_oauth_query",b"").decode("utf-8",errors="replace"),keep_blank_values=True))
    list_query.strict_query(query,{"state","code","error","error_description"})
    verified = notifications.complete_oauth(query.get("state"),query.get("code"),denied=query.get("error") is not None)
    return HTMLResponse("飞书身份已核验，请返回 world 查看并确认具体提醒绑定。" if verified else "飞书身份未完成核验，请返回 world 重新发起。",
        headers={"Cache-Control":"no-store","Referrer-Policy":"no-referrer","Content-Security-Policy":"default-src 'none'","X-Frame-Options":"DENY"})


@router.get("/watches",response_model=SourceNoticeWatchList,response_model_exclude_unset=True)
def watches(request:Request,token:Annotated[str,Depends(bearer)]):
    list_query.strict_query(request.query_params,set())
    return notifications.list_watches(token)


@router.get("/selections/{selection_id}",response_model=SourceNoticeWatchRead,response_model_exclude_unset=True)
def read_watch(selection_id:UUID,request:Request,token:Annotated[str,Depends(bearer)]):
    list_query.strict_query(request.query_params,set())
    return notifications.read_watch(token,str(selection_id))


@router.post("/selections/{selection_id}/enable",response_model=SourceNoticeWatchResult,response_model_exclude_unset=True)
def enable(selection_id:UUID,body:Enable,token:Annotated[str,Depends(bearer)]):
    return notifications.enable(token,str(selection_id),body.selection_version)


@router.post("/selections/{selection_id}/disable",response_model=SourceNoticeWatchControl,response_model_exclude_unset=True)
def disable(selection_id:UUID,body:Version,token:Annotated[str,Depends(bearer)]):
    return notifications.control_watch(token,str(selection_id),body.expected_version,"disable")


@router.post("/selections/{selection_id}/evaluate",response_model=SourceNoticeWatchControl,response_model_exclude_unset=True)
def evaluate(selection_id:UUID,body:Version,token:Annotated[str,Depends(bearer)]):
    return notifications.control_watch(token,str(selection_id),body.expected_version,"evaluate")


@router.post("/selections/{selection_id}/retry",response_model=SourceNoticeWatchControl,response_model_exclude_unset=True)
def retry(selection_id:UUID,body:Version,token:Annotated[str,Depends(bearer)]):
    return notifications.control_watch(token,str(selection_id),body.expected_version,"retry")
