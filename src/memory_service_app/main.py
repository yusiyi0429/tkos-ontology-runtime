"""Standalone HTTP process for the governed TKOS Memory Service."""
from __future__ import annotations

import os
from importlib.metadata import PackageNotFoundError, version as package_version

from fastapi import Depends, FastAPI

from adapter.auth import require_clark_auth
from adapter.routes_dynamic import router as clark_dynamic_router
from adapter.routes_entities import router as clark_entities_router
from adapter.routes_health import router as clark_health_router
from adapter.routes_static import router as clark_static_router
from memory_service_app.routes_native import router as native_router
from memory_service_runtime.governed.dashboard_routes import router as dashboard_router
from memory_service_runtime.governed.routes import install_errors, router as governed_router
from memory_service_runtime.governed.task_writeback_routes import router as task_writeback_router
from memory_service_runtime.governed.world_app_routes import router as world_app_router
from memory_service_runtime.governed.world_app_personal_routes import router as world_app_personal_router
from memory_service_runtime.governed.world_app_requests_routes import router as world_app_requests_router
from memory_service_runtime.governed.world_app_sources_routes import router as world_app_sources_router
from memory_service_runtime.governed.world_service_sources_routes import router as world_service_sources_router
from memory_service_runtime.governed.world_service_candidates_routes import router as world_service_candidates_router
from memory_service_runtime.governed.world_company_context_routes import router as world_company_context_router
from memory_service_runtime.governed.world_app_source_corrections_routes import router as world_app_source_corrections_router
from memory_service_runtime.governed.world_app_source_runs_routes import router as world_app_source_runs_router
from memory_service_runtime.governed.world_app_source_notifications_routes import router as source_notifications_router, RedactOAuthQuery
from memory_service_runtime.governed.world_app_source_observability_routes import router as world_app_source_observability_router
from memory_service_app import narrative
from memory_service_runtime.governed.workspace_routes import router as workspace_router
from memory_service_app.limits import BodyLimitMiddleware
from memory_service_runtime import observability

try:
    _VERSION = package_version("tkos-memory-service")  # 与 pyproject 同一个版本号，不再各写一份
except PackageNotFoundError:
    _VERSION = "0+unknown"

app = FastAPI(
    title="TKOS Memory Service",
    version=_VERSION,
    description=(
        "Standalone governed Memory Service with a native API and a temporary "
        "Clark GraphKnowledge compatibility façade."
    ),
)

app.include_router(native_router)
app.include_router(governed_router)
app.include_router(task_writeback_router)
app.include_router(world_app_router)
app.include_router(world_app_personal_router)
app.include_router(world_app_requests_router)
app.include_router(world_app_sources_router)
app.include_router(world_service_sources_router)
app.include_router(world_service_candidates_router)
app.include_router(world_company_context_router)
app.include_router(world_app_source_corrections_router)
app.include_router(world_app_source_runs_router)
app.include_router(source_notifications_router)
app.include_router(world_app_source_observability_router)
app.include_router(dashboard_router)
app.include_router(workspace_router)
from memory_service_runtime.governed.governance import router as governance_router
app.include_router(governance_router)
app.include_router(narrative.router)
# 远程 MCP 的登录（ADR-0017）：设了对外地址才挂，授权服务要 mcp 库（部署时装进镜像）。
_PUBLIC_URL = os.environ.get("TKOS_WORLD_PUBLIC_URL", "").strip()
if _PUBLIC_URL:
    from memory_service_runtime.governed.oauth_routes import routes as oauth_routes
    app.router.routes.extend(oauth_routes(_PUBLIC_URL))
install_errors(app)
observability.ensure_handler()
app.add_middleware(BodyLimitMiddleware)
app.add_middleware(observability.RequestIdMiddleware)
app.add_middleware(RedactOAuthQuery)


@app.middleware("http")
async def narrative_health(request, call_next):
    if request.method == "GET" and request.url.path == "/healthz" and not request.headers.get("authorization") and narrative.enabled():
        from starlette.concurrency import run_in_threadpool
        return await run_in_threadpool(narrative.public_health)
    return await call_next(request)
_clark_auth = [Depends(require_clark_auth)]
app.include_router(clark_health_router, dependencies=_clark_auth)
app.include_router(clark_static_router, dependencies=_clark_auth)
app.include_router(clark_entities_router, dependencies=_clark_auth)
app.include_router(clark_dynamic_router, dependencies=_clark_auth)
