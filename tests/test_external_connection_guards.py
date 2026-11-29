"""外接数据库与对象存储的两道连接护栏（ADR-0019 第 3、4 节）。

- 对象存储可选 CA 文件：自建 MinIO 用内部 CA 签 https 证书时，经 WORLD_OBJECT_STORE_CA_FILE 传给 botocore；
- 连接池与 Worker 的每条新连接先核库名和身份：设了 DATABASE_EXPECTED_DBNAME / DATABASE_EXPECTED_USER 才核。
"""
from __future__ import annotations

import os

import psycopg
import pytest
from psycopg_pool import PoolTimeout

from memory_service_runtime import object_store
from memory_service_runtime.config import RuntimeConfig, RuntimeConfigError
from memory_service_runtime.governed import db
from memory_service_runtime.worker import RuntimeWorker

STORE = {
    "WORLD_OBJECT_STORE_ENDPOINT": "https://objects.test",
    "WORLD_OBJECT_STORE_ACCESS_KEY": "synthetic-access",
    "WORLD_OBJECT_STORE_SECRET_KEY": "synthetic-secret",
}


def test_no_ca_file_keeps_the_old_settings():
    assert object_store.settings(STORE)["ca_file"] is None


def test_ca_file_reaches_botocore_as_the_verify_path(tmp_path):
    pytest.importorskip("botocore")
    ca = tmp_path / "internal-ca.pem"
    ca.write_text("synthetic\n", encoding="utf-8")
    settings = object_store.settings({**STORE, "WORLD_OBJECT_STORE_CA_FILE": str(ca)})
    assert settings["ca_file"] == str(ca) and settings["verify_tls"] is True
    client = object_store.create_client(**settings)
    try:
        assert client._endpoint.http_session._verify == str(ca)
    finally:
        client.close()


def test_without_ca_file_botocore_still_verifies_with_its_own_roots():
    pytest.importorskip("botocore")
    client = object_store.create_client(**object_store.settings(STORE))
    try:
        assert client._endpoint.http_session._verify is True
    finally:
        client.close()


def test_ca_file_with_tls_verification_off_is_a_configuration_error(tmp_path):
    ca = tmp_path / "internal-ca.pem"
    ca.write_text("synthetic\n", encoding="utf-8")
    with pytest.raises(RuntimeConfigError):
        object_store.settings({**STORE, "WORLD_OBJECT_STORE_VERIFY_TLS": "false", "WORLD_OBJECT_STORE_CA_FILE": str(ca)})


def test_unreadable_ca_file_fails_at_configuration_without_echoing_the_path(tmp_path):
    missing = tmp_path / "no-such-ca.pem"
    with pytest.raises(RuntimeConfigError) as error:
        object_store.settings({**STORE, "WORLD_OBJECT_STORE_CA_FILE": str(missing)})
    assert "no-such-ca" not in str(error.value)


class FakeConnection:
    """只实现 check_identity 用到的几个方法。"""

    def __init__(self, database: str, current: str, session: str | None = None) -> None:
        self.row = (database, current, current if session is None else session)
        self.rolled_back = self.closed = False

    def cursor(self, row_factory=None):
        connection = self

        class Cursor:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def execute(self, query):
                assert query == "SELECT current_database(), current_user, session_user"
                return self

            def fetchone(self):
                return connection.row

        return Cursor()

    def rollback(self):
        self.rolled_back = True

    def close(self):
        self.closed = True


@pytest.fixture
def expected(monkeypatch):
    monkeypatch.setenv("DATABASE_EXPECTED_DBNAME", "world_db")
    monkeypatch.setenv("DATABASE_EXPECTED_USER", "world_app")


def test_identity_is_not_checked_when_nothing_is_expected(monkeypatch):
    monkeypatch.delenv("DATABASE_EXPECTED_DBNAME", raising=False)
    monkeypatch.delenv("DATABASE_EXPECTED_USER", raising=False)
    conn = FakeConnection("anything", "anyone")
    db.check_identity(conn)
    assert not conn.rolled_back and not conn.closed


def test_matching_identity_leaves_the_connection_idle_and_open(expected):
    conn = FakeConnection("world_db", "world_app")
    db.check_identity(conn)
    assert conn.rolled_back and not conn.closed


@pytest.mark.parametrize("row, item", [
    (("other_db", "world_app", "world_app"), "database"),
    (("world_db", "world_owner", "world_owner"), "user"),
    # ALTER ROLE … SET role 能让 current_user 和登录身份不同：两个都要对上。
    (("world_db", "world_app", "world_owner"), "user"),
    (("world_db", "world_owner", "world_app"), "user"),
])
def test_mismatched_identity_closes_the_connection_without_echoing_values(expected, row, item):
    conn = FakeConnection(*row)
    with pytest.raises(db.DatabaseIdentityError) as error:
        db.check_identity(conn)
    assert str(error.value) == f"DATABASE_IDENTITY_MISMATCH:{item}"
    assert conn.closed
    assert isinstance(error.value, psycopg.OperationalError)  # Worker 的循环按数据库不可用处理，下一轮再试


def test_only_one_expected_value_is_a_configuration_error(monkeypatch):
    monkeypatch.setenv("DATABASE_EXPECTED_DBNAME", "world_db")
    monkeypatch.delenv("DATABASE_EXPECTED_USER", raising=False)
    conn = FakeConnection("world_db", "world_app")
    with pytest.raises(db.DatabaseIdentityError, match="not_configured"):
        db.check_identity(conn)
    assert conn.closed


def test_pool_runs_the_identity_check_on_every_new_connection():
    db._close_pool()
    try:
        assert db._pool("postgresql://unused.test/db", 1, 5)._configure is db.check_identity
    finally:
        db._close_pool()


def test_worker_default_connection_runs_the_identity_check(monkeypatch):
    seen = []
    fake = FakeConnection("world_db", "world_app")
    monkeypatch.setattr(psycopg, "connect", lambda *args, **kwargs: fake)
    monkeypatch.setattr(db, "check_identity", lambda conn: seen.append(conn))
    config = RuntimeConfig.from_env({"DATABASE_URL": "postgresql://unused.test/db",
                                     "MEMORY_TENANT": "t", "MEMORY_ORG": "o"})
    assert RuntimeWorker(config, handlers={})._connect() is fake
    assert seen == [fake]


def _expect_on_real_database(monkeypatch, *, database: str, user: str) -> None:
    monkeypatch.setenv("DATABASE_EXPECTED_DBNAME", database)
    monkeypatch.setenv("DATABASE_EXPECTED_USER", user)


@pytest.mark.db
def test_real_connection_passes_with_its_own_identity_and_fails_with_another(monkeypatch):
    url = os.environ["DATABASE_URL"]
    with psycopg.connect(url) as probe:
        database, user = probe.execute("SELECT current_database(), current_user").fetchone()
    _expect_on_real_database(monkeypatch, database=database, user=user)
    with psycopg.connect(url) as conn:
        db.check_identity(conn)
        assert conn.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
    _expect_on_real_database(monkeypatch, database=database + "_elsewhere", user=user)
    conn = psycopg.connect(url)
    with pytest.raises(db.DatabaseIdentityError):
        db.check_identity(conn)
    assert conn.closed


@pytest.mark.db
def test_pool_gives_no_connection_to_a_caller_when_the_identity_is_wrong(monkeypatch):
    url = os.environ["DATABASE_URL"]
    with psycopg.connect(url) as probe:
        database, user = probe.execute("SELECT current_database(), current_user").fetchone()
    _expect_on_real_database(monkeypatch, database=database, user=user + "_elsewhere")
    db._close_pool()
    try:
        with pytest.raises(PoolTimeout):
            with db._pool(url, 1, 5).connection(timeout=2):
                pass
    finally:
        db._close_pool()
    _expect_on_real_database(monkeypatch, database=database, user=user)
    try:
        with db._pool(url, 1, 5).connection(timeout=5) as conn:
            assert conn.execute("SELECT 1 AS one").fetchone()["one"] == 1
    finally:
        db._close_pool()
