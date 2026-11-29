"""健康检查与适配层连不上库：响应只说不可达，服务端日志只记异常类名。

连接串写坏时 libpq 的报错会带出密码片段，从里面取主机名试过三种切法都漏（见 #493），所以地址也不进日志。"""
from __future__ import annotations

import logging
import re

from fastapi import HTTPException
import pytest

from adapter.deps import get_conn
from adapter.settings import Settings as AdapterSettings
from memory_service_app.health import build_health_report
from memory_service_app.settings import Settings

UNREACHABLE = "postgresql://leaky_user@127.0.0.1:1/leaky_database"
DETAILS = ("127.0.0.1", "leaky_user", "leaky_database", "port 1", "connection")


def test_the_health_report_names_the_failure_without_connection_details(caplog):
    caplog.set_level(logging.WARNING)
    report = build_health_report(Settings(memory_tenant="t", memory_org="o", database_url=UNREACHABLE,
                                          db_connect_timeout=1))
    assert report.db is False and report.ok is False
    text = " ".join(report.warnings)
    assert "数据库不可达" in text and not any(detail in text for detail in DETAILS)
    logged = [record.getMessage() for record in caplog.records if record.name == "world.memory.health"]
    assert logged == ["health check could not reach the database error=OperationalError"]


@pytest.mark.parametrize("url", [
    "postgresql://leaky_user:se@cret@127.0.0.1:1/leaky_database",
    "postgresql://leaky_user:se%zzcret@127.0.0.1:1/leaky_database",
    "postgresql://leaky_user:se/cret@127.0.0.1:1/leaky_database",
    "postgresql://leaky_user:se@cr:et@127.0.0.1:1/leaky_database",
    "postgresql://leaky_user:se@cr/et@127.0.0.1:1/leaky_database",
    "postgresql://leaky_user@127.0.0.1:1/leaky_database?password=se@cret",
    "host=127.0.0.1 port=1 user=leaky_user password=a://se@cret dbname=leaky_database",
])
def test_a_malformed_password_never_reaches_the_server_log(caplog, url):
    caplog.set_level(logging.WARNING)
    build_health_report(Settings(memory_tenant="t", memory_org="o", database_url=url, db_connect_timeout=1))
    with pytest.raises(HTTPException):
        next(get_conn(AdapterSettings(memory_tenant="t", memory_org="o", database_url=url, db_connect_timeout=1)))
    logged = [(record.name, record.getMessage()) for record in caplog.records
              if record.name in {"world.memory.health", "world.adapter"}]
    assert [name for name, _ in logged] == ["world.memory.health", "world.adapter"]
    assert all(re.fullmatch(r"(health check could not reach the database|memory_service database unreachable)"
                            r" error=[A-Za-z]+", message) for _, message in logged), logged


def test_the_adapter_503_does_not_echo_the_database_error():
    dependency = get_conn(AdapterSettings(memory_tenant="t", memory_org="o", database_url=UNREACHABLE,
                                          db_connect_timeout=1))
    with pytest.raises(HTTPException) as caught:
        next(dependency)
    assert caught.value.status_code == 503
    assert not any(detail in str(caught.value.detail) for detail in DETAILS)
