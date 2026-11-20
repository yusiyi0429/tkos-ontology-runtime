"""准备本人动作时参数不合动作模型：422 INVALID_REQUEST 说出是哪个字段、错在哪一类，不回显调用者填的值（A33）。

不连库：参数在开事务之前就校验，小应用只装错误处理器和本人动作的路由。
"""
from __future__ import annotations

from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from memory_service_runtime.governed import world_app_personal_routes
from memory_service_runtime.governed.routes import install_errors

SECRET = "a33-caller-value-7f3c9e"
TARGET = {"object_id": str(uuid4()), "revision_id": str(uuid4()), "expected_version": 1}


def _prepare(body: dict):
    app = FastAPI()
    install_errors(app)
    app.include_router(world_app_personal_routes.router)
    return TestClient(app).post("/v1/world-app/personal-actions/prepare", json=body,
                                headers={"Authorization": "Bearer not-checked-before-the-model"})


@pytest.mark.parametrize(("body", "expected"), [
    pytest.param({"action_type": "world_assign", "target": TARGET,
                  "params": {"principal_id": str(uuid4()), "nickname": SECRET}},
                 {"path": "params.nickname", "type": "extra_forbidden"}, id="unknown-field"),
    pytest.param({"action_type": "world_assign", "target": TARGET, "params": {}},
                 {"path": "params.principal_id", "type": "missing"}, id="missing-field"),
    pytest.param({"action_type": "world_start", "target": TARGET, "params": {"content": {"text": 9876543210}}},
                 {"path": "params.content.text", "type": "string_type"}, id="wrong-type"),
])
def test_a_rejected_field_is_named_with_its_path_and_error_type(body, expected):
    response = _prepare(body)
    assert response.status_code == 422, response.text
    error = response.json()["error"]
    assert error["code"] == "INVALID_REQUEST"
    assert error["fields"] == [expected]
    assert SECRET not in response.text and "9876543210" not in response.text


def test_allowed_values_from_the_contract_are_given_but_not_what_the_caller_sent():
    response = _prepare({"action_type": "world_deliver", "target": TARGET, "params": {"outcome": SECRET}})
    assert response.status_code == 422, response.text
    assert response.json()["error"]["fields"] == [{"path": "params.outcome", "type": "literal_error",
                                                   "expected": "'withdrawn'"}]
    assert SECRET not in response.text


def test_a_validator_message_that_quotes_the_input_is_left_out():
    """pydantic 的 msg 会带出输入：object_type 的 value_error 就是「<填的值> is not a world 0.3 object type」。"""
    response = _prepare({"action_type": "world_create_object", "params": {"object_type": SECRET}})
    assert response.status_code == 422, response.text
    fields = response.json()["error"]["fields"]
    assert {"path": "params.object_type", "type": "value_error"} in fields
    assert SECRET not in response.text
