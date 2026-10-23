"""The isolated acceptance stack grants the application role exactly what the release grants.

infra.GRANTS takes every table's privileges from the release grant step
(deploy/offline-release/db_admin.py, expected_privileges) rather than a private copy.
The v0.2 SQL oracle deliberately keeps its own UPDATE allowlist as an independent
check, so that list must agree with the release. No database is needed.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

from acceptance.runtime import infra, sql_oracle


RELEASE_DB_ADMIN = Path(__file__).resolve().parents[1] / "deploy" / "offline-release" / "db_admin.py"


def release_db_admin():
    spec = importlib.util.spec_from_file_location("release_db_admin", RELEASE_DB_ADMIN)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_acceptance_grant_step_applies_the_release_classification(monkeypatch) -> None:
    sent = []
    monkeypatch.setattr(infra, "child_python", lambda code, payload, **_: sent.append((code, payload)) or {})
    infra.grant_application_role("owner-url", "app-url")
    [(code, payload)] = sent
    assert code == infra.GRANTS and "expected_privileges" in code
    assert Path(payload["release_db_admin"]) == RELEASE_DB_ADMIN
    assert payload["app"] == infra.APP


def test_sql_oracle_update_allowlist_matches_the_release() -> None:
    assert sql_oracle.MUTABLE_GOV_TABLES == release_db_admin().MUTABLE_GOV_TABLES


def test_invitation_and_rate_limit_tables_never_receive_application_write_grants() -> None:
    release = release_db_admin()
    for table in ("gov_credential_invites", "runtime_credential_claim_limits"):
        assert release.expected_privileges(table) == {"SELECT"}


class _Result:
    def __init__(self, rows):
        self.rows = rows

    def fetchall(self):
        return self.rows

    def fetchone(self):
        return self.rows[0]


class _FakeServer:
    """Records the harness's GRANT/REVOKE statements and answers the app-role check from them."""

    def __init__(self, tables, extra=None):
        self.tables, self.extra, self.statements, self.granted = tables, extra or {}, [], {}

    def connect(self, url):
        server = self

        class Conn:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def execute(self, query, params=None):
                text = query if isinstance(query, str) else query.as_string(None)
                if text.startswith("SELECT to_regprocedure("):
                    return _Result([(False,)])  # 冻结旧版验收库尚无领取函数
                if text.startswith("SELECT tablename FROM"):
                    return _Result([(t,) for t in server.tables])
                if text.startswith("SELECT tablename, has_table_privilege"):
                    verbs = ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE")
                    return _Result([(t, *(v in server.granted.get(t, set()) | server.extra.get(t, set())
                                          for v in verbs)) for t in server.tables])
                server.statements.append(text)
                if text.startswith("REVOKE ALL ON TABLE public."):
                    server.granted[text.split('"')[1]] = set()
                elif text.startswith("GRANT ") and " ON TABLE public." in text:
                    table = text.split('"')[1]
                    server.granted[table] = set(text[len("GRANT "):text.index(" ON TABLE")].split(", "))
                return _Result([])

        return Conn()


def _environment():
    from types import SimpleNamespace
    return SimpleNamespace(values={"APP_DATABASE_URL": "postgresql://app_role@127.0.0.1/tkos_a1_x",
                                   "MIGRATION_DATABASE_URL": "postgresql://owner_role@127.0.0.1/tkos_a1_x"})


TABLES = ["gov_method_agent_bindings", "gov_objects", "gov_object_revisions", "runtime_tasks",
          "runtime_worker_heartbeats", "schema_migrations", "wm_issue_chains"]


def test_independent_harness_grants_follow_the_release(monkeypatch) -> None:
    from acceptance.execution_a3_independent import database

    server = _FakeServer(TABLES)
    monkeypatch.setattr(database.psycopg, "connect", server.connect)
    database.grants(_environment())
    release = release_db_admin()
    assert {t: server.granted[t] for t in TABLES} == {t: release.expected_privileges(t) for t in TABLES}
    assert "DELETE" not in server.granted["runtime_tasks"] | server.granted["runtime_worker_heartbeats"]
    for table in TABLES:
        revoke = server.statements.index(f'REVOKE ALL ON TABLE public."{table}" FROM "app_role"')
        grant = next(i for i, s in enumerate(server.statements) if s.startswith("GRANT ") and f'"{table}"' in s)
        assert revoke < grant


def test_independent_harness_grants_reject_privileges_the_release_does_not_give(monkeypatch) -> None:
    import pytest
    from acceptance.execution_a3_independent import database

    server = _FakeServer(TABLES, extra={"runtime_tasks": {"DELETE"}})
    monkeypatch.setattr(database.psycopg, "connect", server.connect)
    with pytest.raises(AssertionError, match="runtime_tasks"):
        database.grants(_environment())


class _CatalogHarness:
    """Answers the A2/A3 matrix catalog queries as an unprivileged app role holding the given privileges."""

    def __init__(self, privileges):
        self.privileges = privileges

    def app_connection(self):
        identity = {"current_user": "app_role", "session_user": "app_role", "rolsuper": False,
                    "rolbypassrls": False, "rolcreatedb": False, "rolcreaterole": False}
        tables = [{"name": table, "relrowsecurity": True, "relforcerowsecurity": True, "app_owns": False,
                   **{"can_" + verb.lower(): verb in granted
                      for verb in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE")}}
                  for table, granted in sorted(self.privileges.items())]

        class Conn:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def execute(self, query, params=None):
                return _Result(tables if "FROM pg_class" in query else [identity])

        return Conn()


# A2's own tables plus later tables whose release grants differ from the 2026-09-10 list.
CATALOG_TABLES = ["gov_objects", "gov_object_revisions", "gov_formation_round_state",
                  "gov_round_formal_submissions", "gov_composition_confirmations", "gov_mission_index",
                  "gov_activation_records", "gov_execution_state", "gov_method_state",
                  "gov_method_agent_bindings", "gov_protocol_policies"]


def test_matrix_catalog_follows_the_release_for_later_tables() -> None:
    from acceptance.composition_a2_independent import run, storage

    release = release_db_admin()
    harness = _CatalogHarness({t: release.expected_privileges(t) for t in CATALOG_TABLES})
    result = storage.catalog(harness, new_tables=run.NEW_TABLES, mutable_tables=run.MUTABLE_TABLES)
    assert [row["name"] for row in result["tables"]] == sorted(CATALOG_TABLES)


def test_matrix_catalog_rejects_privileges_that_diverge_from_the_release() -> None:
    import pytest
    from acceptance.composition_a2_independent import run, storage

    release = release_db_admin()
    expected = {t: release.expected_privileges(t) for t in CATALOG_TABLES}
    for table, privileges in (("gov_activation_records", expected["gov_activation_records"] | {"UPDATE"}),
                              ("gov_method_state", expected["gov_method_state"] - {"UPDATE"})):
        with pytest.raises(AssertionError, match=table):
            storage.catalog(_CatalogHarness({**expected, table: privileges}),
                            new_tables=run.NEW_TABLES, mutable_tables=run.MUTABLE_TABLES)
