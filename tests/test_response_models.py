"""governed 的每个接口都给成功响应写准确的模型（#20）：没有模型，契约里响应是空 schema，oasdiff 看不见删字段。

带模型的路由还要 response_model_exclude_unset=True：有的路径不给的键照旧不出现，不补成默认值。不回 JSON 的接口
（HTML、文件字节）没有可校验的模型，列进 NOT_JSON 并写明原因，它们要显式声明 response_class。不连数据库。
"""
from __future__ import annotations

from fastapi.datastructures import DefaultPlaceholder
from fastapi.routing import APIRoute, iter_route_contexts
import pytest

from scripts.export_openapi import EXPORT_ENV

# 不回 JSON 的接口：路由直接回 Response，没有可校验的 response_model，由 response_class 在契约里声明内容类型。
NOT_JSON = frozenset({
    ("GET", "/v1/world-app/source-notifications/oauth/callback"),  # 飞书 OAuth 回跳，浏览器里显示一页纯文字 HTML
    ("GET", "/v1/evidence-assets/{object_id}/revisions/{revision_id}"),  # 证据原件，按上传时声明的 media_type 原样回字节
    ("GET", "/v1/world/client/wheel"),  # world 客户端的 wheel 文件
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
    assert sorted(set(governed) - typed - NOT_JSON) == [], "give the new operation an exact response model"
    assert sorted(operation for operation in NOT_JSON if operation not in governed or operation in typed
                  or isinstance(governed[operation].response_class, DefaultPlaceholder)) == []
    assert sorted(operation for operation in typed if not governed[operation].response_model_exclude_unset) == []


def test_wheel_download_declares_a_binary_success_response(governed):
    route = governed[("GET", "/v1/world/client/wheel")]
    assert set(route.responses[200]["content"]) == {"application/octet-stream"}
