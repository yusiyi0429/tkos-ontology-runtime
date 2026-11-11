"""外接库（ADR-0019）下的 db_admin.py：没有超级用户，迁移身份跑 grants/verify，备份身份取指纹，preflight 核三个身份。

在隔离 PostgreSQL 里照给数据库负责人的清单（artifacts 里的 app-host-4-postgres.sql，ADR-0019 第 2 节）建三个随机名字的身份和
一个属主是迁移身份的库，装 vector，用迁移身份跑完全部迁移，再逐项验证；结束时删库删身份。
要超级用户建身份和库，所以只在迁移所有者那一轮（TEST_ADMIN_DATABASE_URL）跑。
"""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import secrets
import uuid

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
import pytest

from memory_service_app.migrate import migrate
from tests.conftest import DATABASE_URL

pytestmark = [pytest.mark.db, pytest.mark.owner]

DEPLOY = Path(__file__).resolve().parents[1] / "deploy"


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


RELEASE = load("release_db_admin_external", DEPLOY / "offline-release" / "db_admin.py")
REMOTE = load("remote_db_admin_external", DEPLOY / "remote-production" / "db_admin.py")


@pytest.fixture(scope="module")
def external():
    """建三个身份与库（照清单），迁移到最新；产出连接串与期望值。"""
    suffix = uuid.uuid4().hex[:10]
    database = f"tkos_ext_{suffix}"
    roles = {kind: f"tkos_ext_{suffix}_{kind}" for kind in ("migration", "app", "backup")}
    passwords = {kind: secrets.token_hex(16) for kind in roles}
    admin_url = make_conninfo(os.environ.get("TEST_ADMIN_DATABASE_URL", DATABASE_URL), dbname="postgres")
    params = conninfo_to_dict(admin_url)
    host, port = params.get("host", "127.0.0.1"), str(params.get("port", "5432"))
    urls = {kind: f"postgresql://{roles[kind]}:{passwords[kind]}@{host}:{port}/{database}" for kind in roles}
    with psycopg.connect(admin_url, autocommit=True) as admin:
        for kind, role in roles.items():
            admin.execute(sql.SQL(
                "CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION "
                + ("BYPASSRLS" if kind == "backup" else "NOBYPASSRLS")
            ).format(sql.Identifier(role), sql.Literal(passwords[kind])))
        admin.execute(sql.SQL("ALTER ROLE {} SET default_transaction_read_only = on").format(
            sql.Identifier(roles["backup"])))
        admin.execute(sql.SQL("GRANT pg_read_all_data TO {}").format(sql.Identifier(roles["backup"])))
        admin.execute(sql.SQL("CREATE DATABASE {} OWNER {} TEMPLATE template0 ENCODING 'UTF8'").format(
            sql.Identifier(database), sql.Identifier(roles["migration"])))
        admin.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(sql.Identifier(database)))
        admin.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}, {}, {}").format(
            sql.Identifier(database), *(sql.Identifier(roles[k]) for k in ("migration", "app", "backup"))))
    database_admin_url = make_conninfo(admin_url, dbname=database)
    try:
        with psycopg.connect(database_admin_url, autocommit=True) as admin:
            admin.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
            admin.execute(sql.SQL("GRANT USAGE, CREATE ON SCHEMA public TO {}").format(
                sql.Identifier(roles["migration"])))
            admin.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}, {}").format(
                sql.Identifier(roles["app"]), sql.Identifier(roles["backup"])))
            admin.execute("CREATE EXTENSION IF NOT EXISTS vector")
        migrate(urls["migration"])
        with psycopg.connect(database_admin_url) as admin:
            # 一行受 FORCE RLS 保护的数据：不能绕过 RLS 的身份数不到它，指纹就会和超级用户的不一样。
            admin.execute("INSERT INTO gov_scopes(tenant_id, company_id) VALUES (%s, %s)",
                          (f"tenant-{suffix}", f"company-{suffix}"))
        yield {"database": database, "roles": roles, "urls": urls, "host": host, "port": port,
               "admin_url": database_admin_url}
    finally:
        with psycopg.connect(admin_url, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(database)))
            for role in roles.values():
                admin.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role)))


@pytest.fixture
def deploy_env(external, monkeypatch):
    """compose.external.yaml 给一次性服务的那些变量；没有 POSTGRES_ADMIN_URL。"""
    monkeypatch.delenv("POSTGRES_ADMIN_URL", raising=False)
    values = {
        "POSTGRES_APP_URL": external["urls"]["app"],
        "POSTGRES_MIGRATION_URL": external["urls"]["migration"],
        "POSTGRES_BACKUP_URL": external["urls"]["backup"],
        "POSTGRES_EXPECTED_HOST": external["host"],
        "POSTGRES_EXPECTED_PORT": external["port"],
        "POSTGRES_EXPECTED_DB": external["database"],
        "POSTGRES_EXPECTED_ROLE_APP": external["roles"]["app"],
        "POSTGRES_EXPECTED_ROLE_MIGRATION": external["roles"]["migration"],
        "POSTGRES_EXPECTED_ROLE_BACKUP": external["roles"]["backup"],
        "POSTGRES_APP_USER": external["roles"]["app"],
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    return values


def test_migration_identity_runs_grants_and_verify_without_a_superuser(deploy_env):
    granted = RELEASE.grants()
    assert granted["ok"] is True and granted["tables"] > 90
    checked = RELEASE.verify()
    assert checked["ok"] is True and checked["app_role_unprivileged"] is True
    assert checked["governed_rls_forced"] > 60


def test_grants_refuse_when_both_the_superuser_and_the_migration_identity_are_given(deploy_env, monkeypatch, external):
    monkeypatch.setenv("POSTGRES_ADMIN_URL", external["admin_url"])
    with pytest.raises(RuntimeError, match="AMBIGUOUS_GRANT_IDENTITY"):
        RELEASE.grants()


def test_preflight_passes_on_the_identities_from_the_list(deploy_env):
    RELEASE.grants()
    if not os.environ.get("TKOS_OBJECT_STORE_ENDPOINT"):
        pytest.skip("隔离栈没给对象存储变量")
    report = RELEASE.preflight()
    assert report["ok"] is True
    assert report["migration"] == {"database_owner": True, "superuser": False}
    assert report["backup"] == {"bypassrls": True, "default_read_only": True, "pg_read_all_data": True}
    assert report["app"] == {"role_flags_clear": True}
    assert report["object_store"]["versioning"] and report["object_store"]["object_lock"]
    assert report["image_pool_identity_check"] is True


def _preflight_problems(monkeypatch) -> list[str]:
    monkeypatch.setattr(RELEASE, "_check_object_store", lambda problems, report: None)
    with pytest.raises(RELEASE.PreflightFailed) as failed:
        RELEASE.preflight()
    return failed.value.problems


def test_preflight_names_an_application_role_that_can_bypass_rls(deploy_env, external, monkeypatch):
    with psycopg.connect(external["admin_url"], autocommit=True) as admin:
        admin.execute(sql.SQL("ALTER ROLE {} BYPASSRLS").format(sql.Identifier(external["roles"]["app"])))
    try:
        assert "app_rolbypassrls" in _preflight_problems(monkeypatch)
    finally:
        with psycopg.connect(external["admin_url"], autocommit=True) as admin:
            admin.execute(sql.SQL("ALTER ROLE {} NOBYPASSRLS").format(sql.Identifier(external["roles"]["app"])))


def test_preflight_names_a_backup_role_that_is_not_read_only(deploy_env, external, monkeypatch):
    with psycopg.connect(external["admin_url"], autocommit=True) as admin:
        admin.execute(sql.SQL("ALTER ROLE {} RESET default_transaction_read_only").format(
            sql.Identifier(external["roles"]["backup"])))
    try:
        assert "backup_not_default_read_only" in _preflight_problems(monkeypatch)
    finally:
        with psycopg.connect(external["admin_url"], autocommit=True) as admin:
            admin.execute(sql.SQL("ALTER ROLE {} SET default_transaction_read_only = on").format(
                sql.Identifier(external["roles"]["backup"])))


def test_preflight_refuses_an_expected_database_the_urls_do_not_name(deploy_env, monkeypatch):
    monkeypatch.setenv("POSTGRES_EXPECTED_DB", "tkos_some_other_database")
    problems = _preflight_problems(monkeypatch)
    assert {"app_url_dbname", "migration_url_dbname", "backup_url_dbname"} <= set(problems)


def test_a_migration_role_that_is_not_the_database_owner_is_refused(deploy_env, monkeypatch, external):
    # 用应用身份冒充迁移身份：连接串和期望值对得上，但它不是库属主。预检先拦在身份重名上，grants 拦在属主上。
    monkeypatch.setenv("POSTGRES_MIGRATION_URL", external["urls"]["app"])
    monkeypatch.setenv("POSTGRES_EXPECTED_ROLE_MIGRATION", external["roles"]["app"])
    assert "roles_not_distinct" in _preflight_problems(monkeypatch)
    with pytest.raises(RuntimeError, match="MIGRATION_ROLE_NOT_DATABASE_OWNER"):
        RELEASE.grants()


def test_backup_identity_fingerprint_equals_the_superuser_fingerprint(deploy_env, monkeypatch, external):
    ours = RELEASE.fingerprint()
    monkeypatch.setenv("POSTGRES_ADMIN_URL", external["admin_url"])
    theirs = REMOTE.fingerprint()
    assert ours["ok"] is True and ours["tables"] == theirs["tables"] > 90
    assert ours["sha256"] == theirs["sha256"]


def test_fingerprint_refuses_an_identity_that_cannot_bypass_rls(deploy_env, monkeypatch, external):
    monkeypatch.setenv("POSTGRES_BACKUP_URL", external["urls"]["migration"])
    monkeypatch.setenv("POSTGRES_EXPECTED_ROLE_BACKUP", external["roles"]["migration"])
    with pytest.raises(RuntimeError, match="BACKUP_ROLE_SUBJECT_TO_RLS_OR_SUPERUSER"):
        RELEASE.fingerprint()
