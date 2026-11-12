"""已退役（#245）的 HTTP 路径不再挂载：带凭证请求也是 404；保留的 /v1/whoami 照常要求凭证。

不连库：退役路径在路由匹配处就结束，不进鉴权。/v1/whoami 带真实凭证返回 200 由
test_service_busy_db.py、test_oauth_client_credentials_db.py 覆盖。
"""
from __future__ import annotations

from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from memory_service_app.main import app

ID = uuid4()
RETIRED = [
    "/v1/governance/method/tasks",
    f"/v1/governance/objects/{ID}/actions",
    f"/v1/governance/review-windows/{ID}",
    "/v1/governance/sources",
    f"/v1/governance/sources/contexts/{ID}",
    f"/v1/governance/sources/{ID}",
    "/v1/governance/tasks",
    f"/v1/dashboard/action-receipts/{ID}",
    "/v1/dashboard/catalog/objects",
    f"/v1/dashboard/evidence-assets/{ID}/revisions/{ID}",
    "/v1/dashboard/objects",
    f"/v1/dashboard/objects/{ID}",
    f"/v1/dashboard/objects/{ID}/downstream",
    f"/v1/dashboard/objects/{ID}/receipts",
    f"/v1/dashboard/objects/{ID}/reviews",
    f"/v1/dashboard/objects/{ID}/revisions",
    f"/v1/dashboard/objects/{ID}/revisions/{ID}",
    "/v1/dashboard/ontology/catalog",
    "/v1/dashboard/ontology/method-map",
    "/v1/dashboard/overview",
    "/v1/identity",
    "/v1/method-profiles",
    f"/v1/method/anchors/{ID}",
    "/v1/method/company-view",
    f"/v1/method/missions/{ID}/handoff",
    f"/v1/method/objects/{ID}/confirmations",
    f"/v1/method/objects/{ID}/recovery",
    f"/v1/method/objects/{ID}/reviews",
    f"/v1/method/pcos/{ID}/review-materials",
    f"/v1/method/research-context-packs/{ID}",
    "/v1/method/strategies",
    "/v1/workspace-scenes",
    f"/v1/workspace-scenes/{ID}",
    "/v1/workspace-sources",
    f"/v1/workspace-sources/contexts/{ID}",
    f"/v1/workspace-sources/{ID}",
    "/v1/workspaces/ceo",
    "/v1/workspaces/dri",
]
RETIRED_WRITES = [
    "/v1/method/research-context-packs",
    "/v1/workspace-scenes/events",
    "/v1/workspace-sources/contexts",
]


@pytest.mark.parametrize("path", RETIRED)
def test_retired_read_path_is_not_found(path):
    response = TestClient(app).get(path, headers={"Authorization": "Bearer retired-path-probe"})
    assert response.status_code == 404


@pytest.mark.parametrize("path", RETIRED_WRITES)
def test_retired_write_path_is_not_found(path):
    response = TestClient(app).post(path, json={}, headers={"Authorization": "Bearer retired-path-probe"})
    assert response.status_code == 404


def test_whoami_is_still_served():
    response = TestClient(app).get("/v1/whoami")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "UNAUTHENTICATED"
