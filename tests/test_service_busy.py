"""SERVICE_BUSY：服务忙（等锁、语句超时、连接池借满）与证据存储或数据库不可用，是两个错误码。

不连库：HTTP 形状用只装了错误处理器的小应用，分类用假连接和假池。真实库上的等锁、池耗尽、连不上，
见 test_governed_timeouts.py、test_governed_pool.py 与 test_service_busy_db.py。
"""
from __future__ import annotations

from contextlib import contextmanager

from fastapi import FastAPI
from fastapi.testclient import TestClient
import psycopg
from psycopg_pool import PoolTimeout
import pytest

from memory_service_runtime.governed import db
from memory_service_runtime.governed.errors import RETRY, GovernedError
from memory_service_runtime.governed.routes import install_errors


def _client() -> TestClient:
    app = FastAPI()
    install_errors(app)

    @app.get("/raise")
    def raise_error(code: str, retry_after: int | None = None):
        raise GovernedError(code, retry_after=retry_after)

    return TestClient(app)


def test_busy_answers_503_with_a_retry_after_header_and_the_same_hint_in_the_body():
    response = _client().get("/raise", params={"code": "SERVICE_BUSY", "retry_after": 7})
    assert response.status_code == 503
    assert response.headers["Retry-After"] == "7"
    assert response.headers["Cache-Control"] == "no-store"
    error = response.json()["error"]
    assert error["code"] == "SERVICE_BUSY"
    assert error["retryable"] is True and error["retry_after_seconds"] == 7
    assert error["retry"] == {"read": RETRY["SERVICE_BUSY"].read, "write": RETRY["SERVICE_BUSY"].write}


def test_busy_without_a_better_figure_uses_the_registered_default():
    response = _client().get("/raise", params={"code": "SERVICE_BUSY"})
    assert response.headers["Retry-After"] == str(RETRY["SERVICE_BUSY"].after_seconds)
    assert response.json()["error"]["retry_after_seconds"] == RETRY["SERVICE_BUSY"].after_seconds


def test_evidence_unavailable_keeps_exactly_its_old_shape():
    """Clients installed before SERVICE_BUSY existed saw only {code, message}; nothing about that answer changes."""
    response = _client().get("/raise", params={"code": "EVIDENCE_UNAVAILABLE", "retry_after": 7})
    assert response.status_code == 503
    assert "Retry-After" not in response.headers
    assert response.json() == {"error": {"code": "EVIDENCE_UNAVAILABLE", "message": "Required evidence could not be verified."}}


def test_every_registered_retry_is_a_503_so_old_clients_treat_it_as_an_outage():
    for code in RETRY:
        assert GovernedError(code).status == 503


class _Conn:
    @contextmanager
    def transaction(self):
        yield


def _run_governed(monkeypatch, failure: BaseException):
    def authenticate(conn, token):
        raise failure

    monkeypatch.setattr(db, "set_timeouts", lambda conn: None)
    monkeypatch.setattr(db, "authenticate", authenticate)
    with pytest.raises(BaseException) as caught:
        with db._governed(_Conn(), "x" * 40, 0.0):
            pass
    return caught.value


@pytest.mark.parametrize("failure", [psycopg.errors.LockNotAvailable("lock_timeout"),
                                     psycopg.errors.QueryCanceled("statement_timeout")])
def test_lock_wait_and_statement_timeout_are_busy_and_retry_after_the_lock_limit(monkeypatch, failure):
    monkeypatch.setenv("GOVERNED_LOCK_TIMEOUT_MS", "2500")
    error = _run_governed(monkeypatch, failure)
    assert isinstance(error, GovernedError)
    assert (error.code, error.status, error.retry_after) == ("SERVICE_BUSY", 503, 3)
    assert error.__cause__ is failure


def test_a_disabled_lock_limit_falls_back_to_the_registered_default(monkeypatch):
    monkeypatch.setenv("GOVERNED_LOCK_TIMEOUT_MS", "0")
    error = _run_governed(monkeypatch, psycopg.errors.QueryCanceled("statement_timeout"))
    assert error.retry_after == RETRY["SERVICE_BUSY"].after_seconds


def test_other_database_failures_are_not_reported_as_busy(monkeypatch):
    failure = psycopg.errors.AdminShutdown("terminating connection")
    assert _run_governed(monkeypatch, failure) is failure


class _Pool:
    """psycopg_pool never says why a checkout timed out; the stats are all there is."""

    def __init__(self, before: dict, after: dict):
        self.stats = [before, after]

    def get_stats(self):
        return self.stats.pop(0)

    def connection(self, timeout):
        raise PoolTimeout(f"couldn't get a connection after {timeout:.2f} sec")


def _checkout(monkeypatch, before: dict, after: dict) -> GovernedError:
    monkeypatch.setenv("DATABASE_URL", "postgresql://unused@127.0.0.1:1/unused")
    monkeypatch.setenv("GOVERNED_POOL_MAX_SIZE", "10")
    monkeypatch.setenv("GOVERNED_POOL_TIMEOUT_SECONDS", "10")
    monkeypatch.setattr(db, "_pool", lambda *args: _Pool(before, after))
    with pytest.raises(GovernedError) as caught:
        with db.transaction("x" * 40):
            pass
    return caught.value


FULL = {"pool_size": 10, "pool_max": 10, "pool_available": 0}


def test_a_full_pool_with_no_new_connection_failures_is_busy_for_the_pool_wait(monkeypatch):
    error = _checkout(monkeypatch, FULL, FULL)
    assert (error.code, error.status, error.retry_after) == ("SERVICE_BUSY", 503, 10)


def test_connection_failures_during_the_wait_mean_the_database_is_unreachable(monkeypatch):
    error = _checkout(monkeypatch, FULL, {**FULL, "connections_errors": 2})
    assert (error.code, error.status, error.retry_after) == ("EVIDENCE_UNAVAILABLE", 503, None)


def test_a_pool_that_never_filled_up_means_connections_are_not_coming(monkeypatch):
    error = _checkout(monkeypatch, {**FULL, "pool_size": 0}, {**FULL, "pool_size": 1})
    assert error.code == "EVIDENCE_UNAVAILABLE"
