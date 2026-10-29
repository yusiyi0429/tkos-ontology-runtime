# Task quality integration acceptance

Synthetic engineering acceptance across real Runtime, Chat and Tianshu HTTP
servers, personal Tianshu MCP, native World application MCP, and the legacy
personal CLI. It uses randomized isolated scopes and temporary client databases.
It does not count as the real three-person pilot or a deployment acceptance.

Prerequisites: locked dependencies in all three checkouts, built Chat `dist`,
and a configured Runtime acceptance stack with its owner/app/admin roles. The
runner compares every database URL to that stack's current configuration,
requires its exact database and role names, and rejects non-loopback addresses
and Clark ports 54350/54351. It never guesses another database on connection
failure. Child processes receive the isolated stack configuration and a small
system-environment allowlist; model/provider credentials are not inherited and
LangSmith is disabled.

```sh
TASK_QUALITY_CHAT_CHECKOUT=/path/to/Chat_Service \
TASK_QUALITY_TIANSHU_CHECKOUT=/path/to/Tianshu-MVP \
python3 acceptance/runtime/infra.py run --migration -- \
  .venv/bin/python -m pytest acceptance/task_quality/test_services.py -q
```

When borrowing another checkout's infra wrapper, set `TASK_QUALITY_STACK_ROOT`
to that configured stack checkout. Set the test child's `PYTHONPATH` explicitly
after the wrapper's `--` so it imports the Runtime checkout under test. The
stack must have that checkout's migrations applied with their existing hashes.

The owner fixture provisions synthetic people and seeds business records through
existing governance paths; Runtime HTTP runs under the distinct application
role. Chat uses a synthetic read-only credential for a different person from the
Task writer. Personal tokens and exact submissions remain in temporary private
files and are never committed or sent to Chat. Client failures report only safe
line locations; captured output is not printed.

Three cases are exercised:

- Legacy CLI: source receipt, exact import/apply, identical retry, read-only
  receipt recovery and fresh quality read.
- Direct personal plugin: exact prepare, refusal without the corresponding
  confirmation, actual submission whose response is deliberately discarded,
  another client's recovery from the saved original submission, identical retry,
  and Tianshu receipt reporting with the actual `verification_command`.
- Managed Source plugin: separate source read/transfer consent, reuse of the
  exact Chat source event, a Source-created new component with a different ID,
  the same loss/recovery/reporting chain and independent read-only verification.

Both plugin cases read current fields on the next round, retain prior component
text/attributes/materials and the unchanged state snapshot, and still show the
pending business governance decision. Unit/HTTP regressions separately reject
wrong sources, baselines, field effects, forged receipts, cross-scope reads,
existing-component overwrite aliases and later corrected sources. No real model,
Feishu call, participant confirmation or production business write is performed.
