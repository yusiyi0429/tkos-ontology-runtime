# Task quality integration acceptance

Synthetic acceptance across actual Runtime, Chat and Tianshu HTTP servers,
personal Tianshu MCP, and `tkos-task-writeback` import/apply/retry. It creates
only randomized isolated scopes and temporary Chat/Tianshu databases.

Prerequisites: locked dependencies in all three checkouts, built Chat `dist`,
and the Runtime isolated acceptance stack on PostgreSQL port 55212. The runner
asserts loopback/55212 and never accepts the Clark-linked database. No real
meeting, participant, production credential or live business scope is used.

From a Runtime checkout with its own isolated stack:

```sh
TASK_QUALITY_CHAT_CHECKOUT=/path/to/Chat_Service \
TASK_QUALITY_TIANSHU_CHECKOUT=/path/to/Tianshu-MVP \
python3 acceptance/runtime/infra.py run --migration -- \
  .venv/bin/python -m pytest acceptance/task_quality/test_services.py -q
```

If the infra runner belongs to another checkout, explicitly set `PYTHONPATH`
and change the child Python working directory to the checkout under test;
otherwise Python may import the other checkout's `tests` package.

The test provisions under the migration owner, runs Runtime under the isolated
application role, issues a synthetic read-only Chat credential, and gives the
synthetic Task owner to the local personal CLI. CLI output and temporary token
files are never committed. Temporary integration files and client databases
are removed; the ordinary Runtime fixture retains only isolated test records.

Assertions: missing outcome → private draft → separately recorded source →
source receipt → exact field package → personal import/apply → identical retry
returns the same receipt → read-only receipt recovery → fresh quality read no
longer reports the outcome missing. This proves transport and persistence,
not model interpretation quality, real participant acceptance or deployment.
