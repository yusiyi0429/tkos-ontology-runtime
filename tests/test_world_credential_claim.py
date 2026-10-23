"""首次领取的私有落盘、自检、拒绝及响应丢失；仅使用合成码和模拟 HTTP。"""
from __future__ import annotations

import io
import json
from pathlib import Path
import httpx
import pytest

from tkos_world_cli import claim
from tkos_world_cli.cli import main

CODE, TOKEN = "c" * 43, "t" * 64
ISSUED = {"token": TOKEN, "principal_id": "synthetic-person", "scope_id": "synthetic-scope", "access_level": "full"}
IDENTITY = {"principal": {"principal_id": "synthetic-person", "principal_type": "human"},
            "scope": {"scope_id": "synthetic-scope"}, "credential": {"access_level": "full"}}


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.delenv("TKOS_WORLD_TOKEN", raising=False)
    path = tmp_path / "code.invite"
    path.write_text(CODE)
    path.chmod(0o600)
    requests = []
    replies = [(200, ISSUED), (200, IDENTITY)]
    client = httpx.Client

    def respond(request):
        requests.append(request)
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return httpx.Response(reply[0], json=reply[1])

    monkeypatch.setattr(claim.httpx, "Client", lambda **kwargs: client(transport=httpx.MockTransport(respond), **kwargs))
    return path, tmp_path / ".tkos-world" / "agent.token", requests, replies


def test_first_use_needs_no_bearer_saves_private_file_then_checks_identity(setup, capsys):
    invite, target, requests, _ = setup
    assert main(["claim", "--api", "https://synthetic.example", "--invite-file", str(invite)]) == 0
    assert target.read_text().strip() == TOKEN and target.stat().st_mode & 0o777 == 0o600
    assert target.parent.stat().st_mode & 0o777 == 0o700
    assert [(r.method, r.url.path) for r in requests] == [("POST", "/v1/credentials/claim"), ("GET", "/v1/whoami")]
    assert "authorization" not in requests[0].headers
    assert json.loads(requests[0].content) == {"invite_code": CODE}
    assert requests[1].headers["Authorization"] == f"Bearer {TOKEN}"
    shown = capsys.readouterr()
    assert CODE not in shown.out + shown.err and TOKEN not in shown.out + shown.err
    assert "自检通过" in shown.out and list(target.parent.glob(".credential-claim-*")) == []


def test_terminal_input_is_hidden_and_never_read_from_argv(setup, monkeypatch):
    _, target, requests, _ = setup
    class Terminal(io.StringIO):
        def isatty(self):
            return True
    monkeypatch.setattr("sys.stdin", Terminal())
    monkeypatch.setattr("sys.stderr", Terminal())
    monkeypatch.setattr(claim.getpass, "getpass", lambda prompt: CODE)
    assert main(["claim", "--api", "https://synthetic.example"]) == 0
    assert target.read_text().strip() == TOKEN and len(requests) == 2


@pytest.mark.parametrize("status", [410, 429, 503, 307])
def test_refusal_or_redirect_keeps_the_existing_file_and_never_echoes_the_response(setup, capsys, status):
    invite, target, requests, replies = setup
    target.parent.mkdir()
    target.write_text("old credential")
    replies[:] = [(status, {"debug": CODE, "token": TOKEN})]
    assert claim.run("https://synthetic.example", invite_file=invite) == 1
    assert target.read_text() == "old credential" and len(requests) == 1
    shown = capsys.readouterr()
    assert TOKEN not in shown.out + shown.err and CODE not in shown.out + shown.err
    assert list(target.parent.glob(".credential-claim-*")) == []


def test_network_loss_never_retries_a_potentially_consumed_invitation(setup, capsys):
    invite, target, requests, replies = setup
    replies[:] = [httpx.ReadError("Synthetic secret-bearing exception: " + TOKEN)]
    assert claim.run("https://synthetic.example", invite_file=invite) == 1
    assert len(requests) == 1 and not target.exists()
    assert TOKEN not in capsys.readouterr().err


@pytest.mark.parametrize("reply", [(401, {}), (200, []), (200, {**IDENTITY, "principal": {"principal_type": "agent"}})])
def test_failed_self_check_retains_the_new_credential_for_recovery(setup, capsys, reply):
    invite, target, requests, replies = setup
    replies[1] = reply
    assert claim.run("https://synthetic.example", invite_file=invite) == 1
    assert target.read_text().strip() == TOKEN and len(requests) == 2
    assert TOKEN not in capsys.readouterr().err


def test_failed_atomic_replace_keeps_old_file_and_private_recovery_file(setup, monkeypatch, capsys):
    invite, target, requests, _ = setup
    target.parent.mkdir()
    target.write_text("old credential")
    def fail(*args):
        raise OSError("Synthetic failed replace")
    monkeypatch.setattr(claim.os, "replace", fail)
    assert claim.run("https://synthetic.example", invite_file=invite) == 1
    [recovery] = target.parent.glob(".credential-claim-*")
    assert recovery.read_text().strip() == TOKEN and recovery.stat().st_mode & 0o777 == 0o600
    assert target.read_text() == "old credential" and len(requests) == 1
    assert str(recovery) in capsys.readouterr().err


@pytest.mark.parametrize("problem", ["public_file", "invalid_code", "directory_target", "symlink_target"])
def test_preflight_problems_do_not_consume_the_invitation(setup, problem, capsys):
    invite, target, requests, _ = setup
    if problem == "public_file":
        invite.chmod(0o644)
    elif problem == "invalid_code":
        invite.write_text("incomplete secret " + TOKEN)
    else:
        target.parent.mkdir()
        target.mkdir() if problem == "directory_target" else target.symlink_to(invite)
    assert claim.run("https://synthetic.example", invite_file=invite) == 1
    assert requests == [] and TOKEN not in capsys.readouterr().err


@pytest.mark.parametrize("url", ["", "http://example.com", "https://user:secret@example.com", "https://example.com/?token=secret"])
def test_insecure_or_credential_bearing_urls_are_refused_before_sending(setup, url):
    invite, _, requests, _ = setup
    assert claim.run(url, invite_file=invite) == 2 and requests == []
