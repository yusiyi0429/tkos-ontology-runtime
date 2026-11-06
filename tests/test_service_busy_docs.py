"""SERVICE_BUSY 的文字只有一个源头：governed/errors.py 的 RETRY 登记。

契约文档逐字引用登记里读、写各自的重试办法，并写出真实的默认上限；Agent 看的技能和对接文档都得点名这个码和该等多久。
登记一改，这里就红，不会出现文档说一套、响应体说另一套。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from memory_service_runtime.governed import db
from memory_service_runtime.governed.errors import RETRY

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = ROOT / "docs" / "runtime-independent-contract.md"
# 随插件发版才到成员手里的，另见 plugins/world 下的技能。
AGENT_TEXTS = ["skills/tkos-world/SKILL.md", "skills/tkos-world-daily/SKILL.md",
               "plugins/world/skills/world-connect/SKILL.md", "plugins/world/skills/world-record/SKILL.md",
               "plugins/world/skills/world-personal/SKILL.md", "plugins/world/skills/world-task-change/SKILL.md",
               "plugins/world/skills/world-requests/SKILL.md", "plugins/world/skills/world-sources/SKILL.md",
               "plugins/world/skills/world-daily/SKILL.md", "plugins/world/skills/world-ask/SKILL.md",
               "docs/nexus-collaboration.md", "docs/clark-workspace-integration.md"]


def test_the_contract_quotes_the_registered_retry_sentences_verbatim():
    doc, retry = CONTRACT.read_text(), RETRY["SERVICE_BUSY"]
    assert f"- Read: {retry.read}" in doc and f"- Write: {retry.write}" in doc
    assert "503 SERVICE_BUSY" in doc and "503 EVIDENCE_UNAVAILABLE" in doc


def test_the_contract_states_the_defaults_the_code_really_has(monkeypatch):
    for name in ("GOVERNED_LOCK_TIMEOUT_MS", "GOVERNED_POOL_TIMEOUT_SECONDS"):
        monkeypatch.delenv(name, raising=False)
    lock_ms, pool_seconds = db._timeouts()[0], db._pool_config()[2]
    assert (lock_ms, pool_seconds) == (5000, 10.0)
    assert RETRY["SERVICE_BUSY"].after_seconds == lock_ms // 1000
    doc = CONTRACT.read_text()
    assert f"default {lock_ms}, so {lock_ms // 1000}" in doc and f"(default {int(pool_seconds)})" in doc


@pytest.mark.parametrize("path", AGENT_TEXTS)
def test_agent_facing_text_names_the_busy_code_and_the_wait(path):
    text = (ROOT / path).read_text()
    assert "SERVICE_BUSY" in text and ("retry_after_seconds" in text or "Retry-After" in text), path
