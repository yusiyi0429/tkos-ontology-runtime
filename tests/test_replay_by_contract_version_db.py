"""#174：重放回执时激活策略按回执里的契约版本取（world 0.3 契约第 1.5 节，ADR-0011 决定 4），内核的真实库测试。

不涉及任何 world 对象：bootstrap 播种一个 scope（每个域一版不写版本的激活策略），控制面再装几版激活策略，然后在
认证事务里直接调 db.authorize_domain。规则：激活策略可以写明它是给哪个契约版本写的（content 的 contract_version）；
不是重放的判权取最新一版；重放（上下文带 replay_contract_version）取写给回执那个版本、或没写版本的最新一版。
装激活策略走控制面（迁移所有者），标 owner。经真 API 的端到端重放见 tests/test_world_v03_upgrade_db.py。
"""
from __future__ import annotations

from dataclasses import replace
import json
import os
from types import SimpleNamespace
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
import pytest

from memory_service_runtime.governed import bootstrap, control, db
from memory_service_runtime.governed.errors import GovernedError

pytestmark = [pytest.mark.db, pytest.mark.owner]
V02, V03 = "tkos.world/0.2", "tkos.world/0.3"
ACTION = "confirm_outcome"  # bootstrap 的激活策略里只有 CEO 能做；后装的几版都不列它


@pytest.fixture
def seeded(monkeypatch, tmp_path):
    monkeypatch.setenv("MIGRATION_DATABASE_URL", os.environ["DATABASE_URL"])
    db._close_pool()
    label = uuid4().hex[:12]
    with psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row) as conn:
        fixture = bootstrap.seed_scope(conn, f"runtime-acceptance-replay-version-{label}",
                                       f"runtime-acceptance-replay-version-company-{label}")

    def install(**extra) -> None:
        """在测试域装下一版激活策略：bootstrap 的角色表去掉 ACTION，另加 extra（例如写明给哪个版本）。"""
        path = tmp_path / f"activation-{uuid4().hex[:8]}.json"
        roles = {action: roles for action, roles in bootstrap.ACTION_ROLES.items() if action != ACTION}
        path.write_text(json.dumps({"action_roles": roles, **extra}), encoding="utf-8")
        with control._connect() as conn:
            control.install_activation_policy(conn, SimpleNamespace(
                scope_id=fixture["scope_id"], domain_id=fixture["domain_id"], content_json=str(path),
                actor="test", reason="replay by contract version"))

    yield SimpleNamespace(**fixture, install=install)
    db._close_pool()


def _allowed(conn, ctx, domain_id: str) -> bool:
    try:
        return [row["role"] for row in db.authorize_domain(conn, ctx, domain_id, ACTION)] == ["CEO"]
    except GovernedError as exc:
        assert exc.code == "FORBIDDEN"
        return False


def _judged(seeded) -> dict:
    """CEO 在测试域做 ACTION：不是重放、重放 0.2 的回执、重放 0.3 的回执，各自判不判得过。"""
    with db.transaction(seeded.actors["ceo"]["token"]) as (conn, ctx):
        return {version: _allowed(conn, replace(ctx, replay_contract_version=version), seeded.domain_id)
                for version in (None, V02, V03)}


def test_a_replay_is_judged_by_the_newest_policy_written_for_its_version_or_for_none(seeded):
    assert _judged(seeded) == {None: True, V02: True, V03: True}  # 只有 bootstrap 那一版：没写版本，各版都用它
    seeded.install(contract_version=V03)  # 原地升级那样装一版写明给 0.3 的
    assert _judged(seeded) == {None: False, V02: True, V03: False}  # 0.2 的重放仍按升级前那一版判


def test_a_later_policy_that_names_no_version_applies_to_every_replay(seeded):
    seeded.install(contract_version=V03)
    seeded.install()
    assert _judged(seeded) == {None: False, V02: False, V03: False}
