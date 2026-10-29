"""Out-of-order delivery of real readback results retains the earliest successful evidence."""
from contextlib import contextmanager
from copy import deepcopy
from types import SimpleNamespace

import pytest

from memory_service_runtime.governed import world_app_source_timing as timing


@pytest.fixture
def outcome_store(monkeypatch):
    original = {"request_digest": "same-request", "action_key": "same-action", "execution_hash": "same-hash",
                "submission_started_at": "2026-10-29T00:00:00+00:00"}
    rows = [{"import_id": "same-import", "status": "task_prepared", "payload": {"execution_timing": original}}]

    @contextmanager
    def transaction(token):
        yield None, SimpleNamespace(principal_id="same-person")

    def advance(conn, ctx, current, status, payload):
        rows.append({**current, "status": status, "payload": deepcopy(payload)})

    monkeypatch.setattr(timing.db, "transaction", transaction)
    monkeypatch.setattr(timing, "require_source_person", lambda conn, ctx, **kwargs: None)
    monkeypatch.setattr(timing, "_previous", lambda *args: deepcopy(rows[-1]["payload"]["execution_timing"]))
    monkeypatch.setattr(timing.sources, "imported", lambda *args: deepcopy(rows[-1]))
    monkeypatch.setattr(timing.sources, "advance_import", advance)
    observation = {"import_ids": ["same-import"], "timing": deepcopy(original)}

    def record(checked_at, state):
        timing.note_outcome(observation, "synthetic-token", result={
            "receipt": {"receipt_id": "same-receipt", "recorded_at": "2026-10-29T00:00:01+00:00"},
            "readback_checked_at": checked_at, "readback": state})
        return deepcopy(rows[-1]["payload"]["execution_timing"])

    return record, original


@pytest.mark.parametrize("first,earlier", [
    ("verified", "verified_but_superseded"), ("verified_but_superseded", "verified")])
def test_earlier_success_arriving_later_replaces_both_readback_time_and_its_state(outcome_store, first, earlier):
    record, original = outcome_store
    later = record("2026-10-29T00:00:04+00:00", first)
    assert later["readback_at"] == "2026-10-29T00:00:04+00:00"

    saved = record("2026-10-29T08:00:02+08:00", earlier)

    assert saved == {**original, "receipt_id": "same-receipt", "submitted_at": "2026-10-29T00:00:01+00:00",
                     "readback_at": "2026-10-29T08:00:02+08:00", "readback": earlier}


@pytest.mark.parametrize("checked_at,state", [
    ("2026-10-29T00:00:04+00:00", "verified"),
    ("2026-10-29T00:00:02+00:00", "verified"),
    ("2026-10-29T00:00:01+00:00", "unavailable"),
    ("2026-10-29T00:00:01+00:00", "mismatch"),
    (None, "verified"),
])
def test_later_equal_failed_or_undated_readback_keeps_existing_success(outcome_store, checked_at, state):
    record, _original = outcome_store
    successful = record("2026-10-29T00:00:02+00:00", "verified_but_superseded")

    assert record(checked_at, state) == successful
