import json

from tests.test_world_cli import FakeApi
from tkos_world_cli.task_writeback import main


def test_a_dropped_response_reuses_the_saved_exact_operation_and_keeps_the_receipt(tmp_path, monkeypatch):
    api = FakeApi()
    calls = []
    command = {"approval_digest": "a" * 64, "action": {"action_type": "world_revise_object", "idempotency_key": "one-stable-operation"}}
    card = {"status": "requires_confirmation", "command": command, "before": {"text": "Wednesday"}, "after": {"text": "Friday"}}

    def reply(path, body):
        if path == "/v1/whoami":
            return 200, {"principal": {"principal_id": "person-1", "principal_type": "human"},
                         "scope": {"scope_id": "scope-1"}, "credential": {"access_level": "full"}}
        if path == "/v1/task-writeback/prepare":
            return 200, card
        if path == "/v1/task-writeback/actions":
            calls.append(body)
            return (0, None) if len(calls) == 1 else (200, {"receipt": {"receipt_id": "receipt-1"}, "readback": "verified"})
        return 404, {}

    api.reply = reply
    monkeypatch.setenv("TKOS_WORLD_API_URL", api.url)
    monkeypatch.setenv("TKOS_WORLD_TOKEN", "synthetic-cli-token")
    source, saved = tmp_path / "input.json", tmp_path / "change.json"
    source.write_text(json.dumps({"task_id": "task-1", "source": {"source_version": "minutes@1"}}))
    try:
        assert main(["prepare", str(source), "--save", str(saved)]) == 0
        assert main(["apply", str(saved), "--approve", "b" * 64, "--confirmed", "Agree to Friday."]) == 2
        assert calls == []
        args = ["apply", str(saved), "--approve", "a" * 64, "--confirmed", "Agree to Friday."]
        assert main(args) == 1
        assert main(args) == 0
        assert calls[0] == calls[1] == command
        result = json.loads(saved.read_text())
        assert result["result"]["receipt"]["receipt_id"] == "receipt-1"
        assert result["confirmed_text"] == "Agree to Friday."
        assert "synthetic-cli-token" not in saved.read_text()
        assert saved.stat().st_mode & 0o777 == 0o600
    finally:
        api.close()


def test_a_fact_state_uses_existing_agent_authority_without_a_human_business_confirmation(tmp_path, monkeypatch):
    api = FakeApi()
    command = {"approval_digest": "a" * 64, "source": {"classification": "fact"},
               "action": {"action_type": "world_refresh_state"}}
    card = {"status": "ready_under_current_authority", "command": command}

    def reply(path, body):
        if path == "/v1/whoami":
            return 200, {"principal": {"principal_id": "agent-1", "principal_type": "agent"},
                         "scope": {"scope_id": "scope-1"}, "credential": {"access_level": "full"}}
        return 200, {"receipt": {"receipt_id": "fact-receipt"}, "readback": "verified"}

    api.reply = reply
    monkeypatch.setenv("TKOS_WORLD_API_URL", api.url)
    monkeypatch.setenv("TKOS_WORLD_TOKEN", "synthetic-agent-token")
    path = tmp_path / "fact.json"
    path.write_text(json.dumps({"api": api.url, "scope_id": "scope-1", "card": card}))
    try:
        assert main(["apply", str(path), "--approve", "a" * 64, "--record-fact"]) == 0
        assert json.loads(path.read_text())["status"] == "verified"
    finally:
        api.close()


def test_a_refused_preparation_remains_saved_and_can_resume_without_losing_the_item(tmp_path, monkeypatch):
    api = FakeApi()
    attempts = []
    def reply(path, body):
        if path == "/v1/whoami":
            return 200, {"principal": {"principal_id": "person-1", "principal_type": "human"},
                         "scope": {"scope_id": "scope-1"}, "credential": {"access_level": "full"}}
        attempts.append(body)
        return (503, {"error": {"code": "TEMPORARY"}}) if len(attempts) == 1 else (200, {"status": "unresolved", "command": None})
    api.reply = reply
    monkeypatch.setenv("TKOS_WORLD_API_URL", api.url)
    monkeypatch.setenv("TKOS_WORLD_TOKEN", "synthetic-preparation-token")
    source, saved = tmp_path / "input.json", tmp_path / "pending.json"
    source.write_text(json.dumps({"task_id": "synthetic-task", "source": {"conclusion_id": "item-3"}}))
    try:
        args = ["prepare", str(source), "--save", str(saved)]
        assert main(args) == 1
        assert json.loads(saved.read_text())["status"] == "preparation_unavailable_or_refused"
        assert json.loads(saved.read_text())["input"]["source"]["conclusion_id"] == "item-3"
        assert main(args) == 0
        assert json.loads(saved.read_text())["card"]["status"] == "unresolved"
        assert attempts[0] == attempts[1]
    finally:
        api.close()


def test_handoff_import_uses_the_persons_configured_entry_and_preserves_an_existing_receipt(tmp_path, monkeypatch):
    api = FakeApi()
    scope = "20000000-0000-4000-8000-000000000001"
    api.reply = lambda path, body: (200, {"principal": {"principal_id": "person-1", "principal_type": "human"},
                                        "scope": {"scope_id": scope}, "credential": {"access_level": "full"}})
    monkeypatch.setenv("TKOS_WORLD_API_URL", api.url)
    monkeypatch.setenv("TKOS_WORLD_TOKEN", "synthetic-handoff-token")
    incoming, saved = tmp_path / "handoff.json", tmp_path / "operation.json"
    packet = {"format": "tkos-task-writeback-handoff/0.1", "scope_id": scope, "input": {"task_id": "task-1"},
              "card": {"status": "requires_confirmation", "command": {"approval_digest": "a" * 64}}}
    incoming.write_text(json.dumps(packet))
    try:
        assert main(["import", str(incoming), "--save", str(saved)]) == 0
        state = json.loads(saved.read_text())
        assert state["api"] == api.url
        state["result"] = {"receipt": {"receipt_id": "already-recorded"}}
        saved.write_text(json.dumps(state))
        assert main(["import", str(incoming), "--save", str(saved)]) == 0
        assert json.loads(saved.read_text())["result"]["receipt"]["receipt_id"] == "already-recorded"
        packet["scope_id"] = "20000000-0000-4000-8000-000000000002"
        incoming.write_text(json.dumps(packet))
        assert main(["import", str(incoming), "--save", str(tmp_path / "wrong.json")]) == 2
        assert not (tmp_path / "wrong.json").exists()
    finally:
        api.close()
