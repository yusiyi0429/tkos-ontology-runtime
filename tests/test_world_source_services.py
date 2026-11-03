"""The bounded service context is server-owned and cannot become a generic writer."""
from contextlib import contextmanager
from dataclasses import replace
from uuid import uuid4

import pytest

from memory_service_runtime.governed import db, service, world_source_services as bounded
from memory_service_runtime.governed.errors import GovernedError
from memory_service_runtime.governed.models import ActionRequest


def _context():
    scope, principal, selection = (str(uuid4()) for _ in range(3))
    return db.AuthContext(scope, "synthetic-tenant", "synthetic-company", principal, "agent", 1, [],
        source_service={"version": 1, "selection_id": selection, "selection_version": 1, "currently_valid": True})


def _action():
    subject = f"{uuid4()}@1"
    return ActionRequest.model_validate({"action_type": "world_record_event", "contract_version": "tkos.world/0.3",
        "target": None, "expected_versions": [], "idempotency_key": "synthetic-source-service-key", "reason": "Synthetic source fact",
        "params": {"category": "meeting", "subject_refs": [subject], "occurred_at": "2026-01-01T00:00:00Z",
                   "content": {"text": "Synthetic meeting evidence."},
                   "declaration": {"scene": subject, "trigger": "Synthetic evidence", "human_acceptance": {"required": False}}}})


@contextmanager
def _operation(monkeypatch, ctx, *, write=False):
    @contextmanager
    def transaction(token):
        yield None, ctx

    monkeypatch.setattr(db, "transaction", transaction)
    with bounded.service_operation("synthetic-service-token", write=write) as grant:
        yield grant


def test_generic_action_and_prepare_reject_before_replay_or_authorization(monkeypatch):
    ctx = _context()
    calls = []
    monkeypatch.setattr(service, "_replay", lambda *args: calls.append("replay"))
    monkeypatch.setattr(service, "_execution_factory", lambda *args: calls.append("authorize"))
    for run in (service.execute_action, service.prepare_action):
        with pytest.raises(GovernedError, match="bounded source") as error:
            run(None, ctx, _action())
        assert error.value.code == "SOURCE_SERVICE_RESTRICTED"
    assert calls == []


def test_service_context_keeps_current_identity_company_and_grant_version(monkeypatch):
    ctx = _context()
    with _operation(monkeypatch, ctx) as grant:
        assert grant["selection_id"] == ctx.source_service["selection_id"]
        db.require_write(ctx)
        for changed in (replace(ctx, scope_id=str(uuid4())), replace(ctx, principal_id=str(uuid4())),
                        replace(ctx, source_service={**ctx.source_service, "version": 2})):
            with pytest.raises(GovernedError) as refused:
                db.require_write(changed)
            assert refused.value.code == "SOURCE_SERVICE_RESTRICTED"
    with pytest.raises(GovernedError) as refused:
        db.require_write(ctx)
    assert refused.value.code == "SOURCE_SERVICE_RESTRICTED"


def test_expired_disabled_and_read_only_connections_do_not_inherit_the_context(monkeypatch):
    ctx = _context()
    with _operation(monkeypatch, ctx):
        for current in (replace(ctx, source_service={**ctx.source_service, "currently_valid": False}),
                        replace(ctx, access_level="read")):
            with pytest.raises(GovernedError) as refused:
                db.require_write(current)
            assert refused.value.code == ("READ_ONLY_CREDENTIAL" if current.access_level == "read" else "SOURCE_SERVICE_RESTRICTED")


def test_unregistered_service_and_human_cannot_open_the_service_context(monkeypatch):
    ctx = _context()
    for current in (replace(ctx, source_service=None), replace(ctx, principal_type="human")):
        with pytest.raises(GovernedError) as refused:
            with _operation(monkeypatch, current):
                pytest.fail("Unconfigured identity entered the bounded service operation")
        assert refused.value.code == "SOURCE_SERVICE_RESTRICTED"


def test_read_only_is_the_first_rejection_even_without_a_service_grant(monkeypatch):
    ctx = replace(_context(), source_service=None, access_level="read")
    with pytest.raises(GovernedError) as refused:
        with _operation(monkeypatch, ctx, write=True):
            pytest.fail("A read-only connection entered a write operation")
    assert refused.value.code == "READ_ONLY_CREDENTIAL"


def test_an_unpersisted_command_is_rejected_before_an_existing_receipt(monkeypatch):
    ctx = _context()
    monkeypatch.setattr(bounded, "require_service", lambda *args, **kwargs: None)

    class NoImport:
        def execute(self, *args):
            return self

        def fetchone(self):
            return None

    calls = []
    monkeypatch.setattr(service, "_replay", lambda *args: calls.append("replay"))
    with _operation(monkeypatch, ctx):
        with pytest.raises(GovernedError) as refused:
            service.execute_action(NoImport(), ctx, _action())
    assert refused.value.code == "SOURCE_SERVICE_RESTRICTED"
    assert calls == []
