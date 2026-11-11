"""The acceptance SQL oracle can snapshot every table of the migrated schema, or names why it excludes one.

Both isolated-stack acceptance runners (acceptance/runtime, acceptance/world_v03) snapshot scopes through
sql_oracle.snapshot_scope. A migration that adds a table the oracle cannot scope stops both runners before
any business check; 0044 and 0056 did that from 2026-10-27 until this test existed.
"""
from __future__ import annotations

import uuid

import pytest

from acceptance.runtime import sql_oracle
from tests.conftest import connect

pytestmark = pytest.mark.db


def test_sql_oracle_reaches_every_table_of_the_migrated_schema() -> None:
    with connect() as conn:
        with pytest.raises(sql_oracle.OracleFailure, match="Expected exactly one visible scope"):
            sql_oracle.snapshot_scope(conn, str(uuid.uuid4()), "oracle-test-tenant", "oracle-test-company")
