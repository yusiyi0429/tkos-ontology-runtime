"""请求 ID 与结构化运行记录：每个请求带回 X-Request-ID，并记一行 http_request。"""
from __future__ import annotations

import json
import logging

from fastapi import FastAPI
from fastapi.testclient import TestClient

from memory_service_runtime import observability


def _app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(observability.RequestIdMiddleware)

    @app.get("/v1/things/{thing_id}")
    def thing(thing_id: str):
        return {"seen": observability.REQUEST_ID.get()}

    return app


def _records(caplog) -> list[dict]:
    return [json.loads(record.getMessage()) for record in caplog.records if record.name == "world.runtime"]


def test_every_response_carries_a_request_id_and_one_log_line(caplog):
    caplog.set_level(logging.INFO, logger="world.runtime")
    response = TestClient(_app()).get("/v1/things/abc")
    request_id = response.headers["x-request-id"]
    assert len(request_id) == 32 and response.json() == {"seen": request_id}
    [line] = _records(caplog)
    assert line["event"] == "http_request" and line["request_id"] == request_id
    assert (line["method"], line["path"], line["status"]) == ("GET", "/v1/things/{thing_id}", 200)
    assert isinstance(line["duration_ms"], float)


def test_a_well_formed_incoming_request_id_is_kept_and_anything_else_replaced(caplog):
    caplog.set_level(logging.INFO, logger="world.runtime")
    client = TestClient(_app())
    kept = client.get("/v1/things/a", headers={"X-Request-ID": "clark-7f3a:trace.01"})
    assert kept.headers["x-request-id"] == "clark-7f3a:trace.01"
    for bad in ("has space", "x" * 129, "a/b", "<script>"):
        replaced = client.get("/v1/things/a", headers={"X-Request-ID": bad})
        assert replaced.headers["x-request-id"] != bad and len(replaced.headers["x-request-id"]) == 32


def test_the_log_line_holds_identifiers_and_timing_only(caplog):
    caplog.set_level(logging.INFO, logger="world.runtime")
    TestClient(_app()).get("/v1/things/secret-looking?token=abc")
    [line] = _records(caplog)
    assert set(line) == {"event", "request_id", "method", "path", "status", "duration_ms"}
    assert "token" not in json.dumps(line)


def test_user_agent_is_bounded_scoped_to_the_request_and_not_logged(caplog):
    caplog.set_level(logging.INFO, logger="world.runtime")
    app = FastAPI()
    app.add_middleware(observability.RequestIdMiddleware)

    @app.get("/client")
    def client_identifier():
        return {"client": observability.USER_AGENT.get()}

    client = TestClient(app)
    client.headers.pop("user-agent")
    assert client.get("/client", headers={"user-agent": "  " + "x" * 1000}).json() == {"client": "x" * 256}
    assert client.get("/client").json() == {"client": None}
    assert observability.USER_AGENT.get() is None
    assert all("client" not in record and "user_agent" not in record for record in _records(caplog))


def test_with_a_log_dir_each_line_also_lands_in_a_capped_rotating_file(tmp_path, monkeypatch):
    monkeypatch.setenv("WORLD_RUNTIME_LOG_DIR", str(tmp_path))
    monkeypatch.setattr(observability, "LOG_FILE_BYTES", 400)
    saved = observability.LOGGER.handlers[:]
    observability.LOGGER.handlers.clear()
    try:
        observability.ensure_handler()
        observability.ensure_handler()
        for n in range(200):
            observability.log("governed_transaction", n=n)
    finally:
        for handler in observability.LOGGER.handlers:
            handler.close()
        observability.LOGGER.handlers[:] = saved
    files = sorted(tmp_path.iterdir())
    assert [f.name for f in files][:2] == ["runtime-api.jsonl", "runtime-api.jsonl.1"]
    assert len(files) == observability.LOG_FILE_COUNT
    assert all(f.stat().st_size <= 400 for f in files)
    last = json.loads((tmp_path / "runtime-api.jsonl").read_text().splitlines()[-1])
    assert last == {"event": "governed_transaction", "request_id": None, "n": 199}


def test_without_a_log_dir_nothing_is_written_to_disk(tmp_path, monkeypatch):
    monkeypatch.delenv("WORLD_RUNTIME_LOG_DIR", raising=False)
    monkeypatch.chdir(tmp_path)
    saved = observability.LOGGER.handlers[:]
    observability.LOGGER.handlers.clear()
    try:
        observability.ensure_handler()
        assert [type(h) for h in observability.LOGGER.handlers] == [logging.StreamHandler]
    finally:
        observability.LOGGER.handlers[:] = saved
    assert list(tmp_path.iterdir()) == []
