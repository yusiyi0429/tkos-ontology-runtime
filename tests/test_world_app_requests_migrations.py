"""The workflow migration preserves existing readers' database privilege boundary."""
import os
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
import pytest

from memory_service_app.migrate import migrate
from tests.conftest import DATABASE_URL
from tests.test_migrations import scratch  # noqa: F401


pytestmark = [pytest.mark.db, pytest.mark.owner]


def test_the_work_item_migration_does_not_promote_existing_reporting_readers(scratch):
    copy, url = scratch
    paths = [copy / name for name in ("0045_world_app_work_items.sql", "0046_world_app_personal_work_items.sql")]
    contents = {path: path.read_bytes() for path in paths}
    for path in paths:
        path.unlink()
    migrate(url)
    reader, writer = "tkos_workflow_reader_" + uuid4().hex[:8], "tkos_workflow_writer_" + uuid4().hex[:8]
    admin_url = make_conninfo(os.environ.get("TEST_ADMIN_DATABASE_URL", DATABASE_URL), dbname="postgres")
    with psycopg.connect(admin_url, autocommit=True) as admin:
        for role in (reader, writer):
            admin.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(role)))
    try:
        with psycopg.connect(url) as owner:
            owner.execute(sql.SQL("GRANT SELECT ON gov_object_revisions TO {}").format(sql.Identifier(reader)))
            owner.execute(sql.SQL("GRANT SELECT, INSERT ON gov_object_revisions TO {}").format(sql.Identifier(writer)))
        for path, content in contents.items():
            path.write_bytes(content)
        assert migrate(url) == [path.name for path in paths]
        with psycopg.connect(url) as owner:
            rights = [owner.execute(
                "SELECT has_table_privilege(%s,'gov_world_app_work_items','SELECT'),"
                "has_table_privilege(%s,'gov_world_app_work_items','INSERT'),"
                "has_table_privilege(%s,'gov_world_app_work_items','UPDATE'),"
                "has_table_privilege(%s,'gov_world_app_work_items','DELETE')", (role, role, role, role)).fetchone()
                for role in (reader, writer)]
        assert rights == [(True, False, False, False), (True, True, False, False)]
    finally:
        with psycopg.connect(make_conninfo(admin_url, dbname=conninfo_to_dict(url)["dbname"]), autocommit=True) as admin:
            for role in (reader, writer):
                admin.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role)))
        with psycopg.connect(admin_url, autocommit=True) as admin:
            for role in (reader, writer):
                admin.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))
