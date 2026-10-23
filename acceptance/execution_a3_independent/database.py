"""Shared helpers for local acceptance databases: socket administration and release grants.

Creating and upgrading an isolated acceptance database is done by
``acceptance/method_v05/database.py``, which checks that the base env reaches the
isolated acceptance container's published port. The original A3 create helper
here pinned 54350 and the 0019 baseline, so it was removed. Never reveals a
password; imports perform no work.
"""
from __future__ import annotations
import importlib.util
from pathlib import Path
import subprocess

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict

from acceptance.protocol_a1_independent.support import Environment

# The 2026-09-11 lists; only the frozen acceptance/method_independent/gates.py still reads them.
MUTABLE_A1 = {'gov_scopes', 'gov_principals', 'gov_credentials', 'gov_role_assignments',
              'gov_objects', 'gov_feedback_state', 'gov_work_item_state',
              'gov_formation_round_state', 'gov_round_formal_submissions'}
CONTROL = {'gov_method_profile_revisions', 'gov_protocol_policies',
           'gov_protocol_support_registry', 'gov_protocol_control_events'}


def socket_sql(container: str, database: str, statement: str):
    # Identifiers are handled by psycopg.sql before stdin. Command text is fixed;
    # POSTGRES_USER resolves only inside the existing private container process.
    run = subprocess.run(['docker', 'exec', '-i', container, 'sh', '-c',
        'exec psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$1"', 'sh', database],
        input=statement, text=True, capture_output=True, timeout=30)
    if run.returncode:
        raise AssertionError('local PostgreSQL administration failed; no credential/log output emitted')


RELEASE_DB_ADMIN = Path(__file__).resolve().parents[2] / 'deploy' / 'offline-release' / 'db_admin.py'
PRIVILEGE_VERBS = ('SELECT', 'INSERT', 'UPDATE', 'DELETE', 'TRUNCATE')


def release_rules():
    """The release grant step (deploy/offline-release/db_admin.py), loaded by path like infra.GRANTS."""
    spec = importlib.util.spec_from_file_location('release_db_admin', RELEASE_DB_ADMIN)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def grants(environment: Environment):
    """Grant the application role exactly the release privileges, then verify them as that role.

    Every table's privileges come from the release's expected_privileges (the same
    source infra.GRANTS uses), after REVOKE ALL; a private copy of the rules here
    drifted before (it granted DELETE on the runtime queue tables).
    """
    release = release_rules()
    app = conninfo_to_dict(environment.values['APP_DATABASE_URL'])['user']
    with psycopg.connect(environment.values['MIGRATION_DATABASE_URL']) as conn:
        tables = [row[0] for row in conn.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename").fetchall()]
        for table in tables:
            conn.execute(sql.SQL('REVOKE ALL ON TABLE public.{} FROM {}').format(
                sql.Identifier(table), sql.Identifier(app)))
            privileges = ', '.join(sorted(release.expected_privileges(table)))
            conn.execute(sql.SQL('GRANT ' + privileges + ' ON TABLE public.{} TO {}').format(
                sql.Identifier(table), sql.Identifier(app)))
        conn.execute(sql.SQL('GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {}').format(sql.Identifier(app)))
        release.grant_credential_claim(conn, app)
    with psycopg.connect(environment.values['APP_DATABASE_URL']) as conn:
        release.verify_credential_claim(conn, app)
        effective = conn.execute(
            "SELECT tablename, " + ", ".join(
                "has_table_privilege(current_user, quote_ident(schemaname)||'.'||quote_ident(tablename), '"
                + verb + "')" for verb in PRIVILEGE_VERBS)
            + " FROM pg_tables WHERE schemaname='public' ORDER BY tablename").fetchall()
    diverged = [row[0] for row in effective
                if {verb for verb, granted in zip(PRIVILEGE_VERBS, row[1:]) if granted}
                != release.expected_privileges(row[0])]
    if diverged:
        raise AssertionError('application role privileges diverge from the release: ' + ', '.join(diverged))
