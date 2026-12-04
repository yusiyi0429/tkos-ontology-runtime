"""governed 的每个接口都给成功响应写准确的模型（#20）：没有模型，契约里响应是空 schema，oasdiff 看不见删字段。

带模型的路由还要 response_model_exclude_unset=True：有的路径不给的键照旧不出现，不补成默认值。UNTYPED 是还没写模型的
接口，后续 PR 逐组补上、清空后连同这份名单一起删；名单里不许留已经写了模型或已经不存在的接口。不连数据库。
"""
from __future__ import annotations

from fastapi.routing import APIRoute, iter_route_contexts
import pytest

from scripts.export_openapi import EXPORT_ENV

UNTYPED = frozenset({
    ("GET", "/v1/action-receipts/{receipt_id}"), ("POST", "/v1/actions"), ("POST", "/v1/actions/prepare"),
    ("POST", "/v1/context-packs"), ("GET", "/v1/context-packs/{snapshot_id}"), ("POST", "/v1/credentials/claim"),
    ("GET", "/v1/domains"), ("POST", "/v1/evidence-assets"),
    ("GET", "/v1/evidence-assets/{object_id}/revisions/{revision_id}"), ("GET", "/v1/object-types"),
    ("GET", "/v1/objects"), ("GET", "/v1/objects/{object_id}"), ("GET", "/v1/objects/{object_id}/action-receipts"),
    ("GET", "/v1/objects/{object_id}/relations"), ("GET", "/v1/objects/{object_id}/responsibility"),
    ("GET", "/v1/objects/{object_id}/revisions"), ("GET", "/v1/objects/{object_id}/revisions/{revision_id}"),
    ("POST", "/v1/task-writeback/actions"), ("POST", "/v1/task-writeback/prepare"),
    ("GET", "/v1/task-writeback/tasks/{task_id}"), ("POST", "/v1/task-writeback/verify"),
    ("GET", "/v1/whoami"),
    ("GET", "/v1/world-app/personal-actions"), ("POST", "/v1/world-app/personal-actions/actions"),
    ("POST", "/v1/world-app/personal-actions/prepare"), ("POST", "/v1/world-app/personal-actions/verify"),
    ("GET", "/v1/world-app/service-candidates"), ("POST", "/v1/world-app/service-candidates/{event_id}/prepare"),
    ("POST", "/v1/world-app/source-notifications/bindings"),
    ("GET", "/v1/world-app/source-notifications/bindings/challenges/{challenge_id}"),
    ("POST", "/v1/world-app/source-notifications/bindings/prepare"),
    ("POST", "/v1/world-app/source-notifications/bindings/revoke"),
    ("GET", "/v1/world-app/source-notifications/connection"),
    ("GET", "/v1/world-app/source-notifications/oauth/callback"),
    ("GET", "/v1/world-app/source-notifications/selections/{selection_id}"),
    ("POST", "/v1/world-app/source-notifications/selections/{selection_id}/disable"),
    ("POST", "/v1/world-app/source-notifications/selections/{selection_id}/enable"),
    ("POST", "/v1/world-app/source-notifications/selections/{selection_id}/evaluate"),
    ("POST", "/v1/world-app/source-notifications/selections/{selection_id}/retry"),
    ("GET", "/v1/world-app/source-notifications/watches"),
    ("GET", "/v1/world-app/source-observations"), ("GET", "/v1/world-app/source-observations/imports"),
    ("GET", "/v1/world-app/sources"), ("POST", "/v1/world-app/sources"), ("GET", "/v1/world-app/sources/imports"),
    ("POST", "/v1/world-app/sources/imports/{import_id}/clarify"),
    ("GET", "/v1/world-app/sources/imports/{import_id}/impact"),
    ("POST", "/v1/world-app/sources/imports/{import_id}/reconcile"),
    ("GET", "/v1/world-app/sources/imports/{import_id}/result"),
    ("POST", "/v1/world-app/sources/imports/{import_id}/retry"), ("POST", "/v1/world-app/sources/prepare"),
    ("GET", "/v1/world-app/sources/{selection_id}"), ("POST", "/v1/world-app/sources/{selection_id}/imports"),
    ("POST", "/v1/world-app/sources/{selection_id}/revoke"), ("GET", "/v1/world-app/sources/{selection_id}/runs"),
    ("POST", "/v1/world-app/sources/{selection_id}/runs"), ("GET", "/v1/world-app/sources/{selection_id}/targets"),
    ("POST", "/v1/world-app/task-changes/actions"), ("POST", "/v1/world-app/task-changes/prepare"),
    ("POST", "/v1/world-app/task-changes/verify"),
    ("GET", "/v1/world-app/work-items"), ("POST", "/v1/world-app/work-items"),
    ("GET", "/v1/world-app/work-items/{item_id}"), ("POST", "/v1/world-app/work-items/{item_id}/confirm"),
    ("POST", "/v1/world-app/work-items/{item_id}/recover"), ("POST", "/v1/world-app/work-items/{item_id}/reject"),
    ("POST", "/v1/world-app/work-items/{item_id}/request"), ("GET", "/v1/world-app/work-items/{item_id}/result"),
    ("POST", "/v1/world-app/work-items/{item_id}/retry"), ("POST", "/v1/world-app/work-items/{item_id}/submit"),
    ("GET", "/v1/world-service/sources/connection"), ("POST", "/v1/world-service/sources/imports"),
    ("POST", "/v1/world-service/sources/imports/{import_id}/clarify"),
    ("POST", "/v1/world-service/sources/imports/{import_id}/correct"),
    ("GET", "/v1/world-service/sources/imports/{import_id}/result"),
    ("POST", "/v1/world-service/sources/imports/{import_id}/retry"),
    ("GET", "/v1/world/client"), ("GET", "/v1/world/client/wheel"), ("POST", "/v1/world/company-context"),
    ("GET", "/v1/world/events"), ("GET", "/v1/world/gates/pending"), ("GET", "/v1/world/objects"),
    ("GET", "/v1/world/objects/{object_id}"), ("GET", "/v1/world/objects/{object_id}/children"),
    ("POST", "/v1/world/objects/{object_id}/context"), ("GET", "/v1/world/objects/{object_id}/events"),
    ("GET", "/v1/world/objects/{object_id}/state"), ("GET", "/v1/world/roster"),
})


@pytest.fixture(scope="module")
def governed():
    """应用挂的 governed 接口 → 路由；按导出契约时的开关导入应用（scripts/export_openapi.py）。"""
    with pytest.MonkeyPatch.context() as patch:
        for name, value in EXPORT_ENV.items():
            patch.setenv(name, value)
        from memory_service_app.main import app
    return {(method, context.path): context.original_route for context in iter_route_contexts(app.routes)
            if isinstance(context.original_route, APIRoute)
            and context.original_route.endpoint.__module__.startswith("memory_service_runtime.governed")
            for method in context.original_route.methods}


def test_every_governed_operation_declares_its_success_response(governed):
    typed = {operation for operation, route in governed.items() if route.response_model is not None}
    assert set(governed) - typed <= UNTYPED, "give the new operation an exact response model"
    assert not UNTYPED - (set(governed) - typed), "remove typed or deleted operations from UNTYPED"
    assert sorted(operation for operation in typed if not governed[operation].response_model_exclude_unset) == []
