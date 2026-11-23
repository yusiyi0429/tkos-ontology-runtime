# Repository Guidelines

## Project Structure & Module Organization

This repository owns the TKOS governance Runtime; Clark is maintained separately.

- `src/memory_service_runtime/governed/`: ontology models, actions, authorization, evidence, and receipts.
- `src/memory_service_runtime/`: persistent task queue and Worker.
- `src/memory_service_app/`: FastAPI entry point, configuration, and append-only SQL migrations in `migrations/`.
- `src/memory_service/` and `src/adapter/`: memory core and Clark compatibility interfaces.
- `src/tkos_world_mcp/` and `src/tkos_world_cli/`: the `tkos-world-mcp` server and the `tkos-world` CLI for tkos.world clients.
- `tests/`: Python regressions; `acceptance/`: independent HTTP/database/storage scenarios.
- `experiments/`: world 0.1 and 0.2 seeding and experiment runners.
- `docs/`, `contracts/`, and `deploy/`: specifications, API snapshots, and environment-specific deployment tools.
- `scripts/`: world 0.2/0.3 contract-table renderers and the world plugin marketplace publisher.

## Build, Test, and Development Commands

Use Python 3.12+ and uv. Configure an isolated PostgreSQL/MinIO environment first; see `acceptance/runtime/README.md` for bootstrap and role-aware command execution. `tests/conftest.py` requires `DATABASE_URL` only for tests marked `db` (they fail without it rather than fall back to a local default); `uv run pytest tests -q -m "not db"` runs everything else without a database.

- `uv sync --frozen --extra s3`: install locked dependencies and development tools.
- `uv run uvicorn memory_service_app.main:app --host 127.0.0.1 --port 8010`: start the configured API locally.
- `uv run tkos-memory-worker`: start the configured Worker.
- `uv run pytest tests -q -m "not db"`: run all database-free regressions; `uv run pytest tests/test_world_v03_dispatch.py -q` runs one file.
- `uv run lint-imports`: check `governed/` import layering and cross-version imports; rules and exceptions are in `pyproject.toml` under `[tool.importlinter]`.
- `uv build`: build the source distribution and wheel.

## Coding Style & Naming Conventions

Use four-space Python indentation, type hints, `snake_case` functions/modules, and `PascalCase` models. JavaScript uses ES modules and two-space indentation. Match surrounding code; no repository-wide formatter is configured, and the only lint commands are CI's minimal ruff rule set and `lint-imports`. Name new migrations `NNNN_description.sql`; never rewrite applied migrations. Preserve existing package and CLI names for compatibility.

## Testing Guidelines

Use pytest (`test_*.py`, `test_*` functions) and Node's built-in runner (`*.test.mjs`). There is no configured coverage-percentage gate. Cover relevant permission, version-conflict, idempotency, and recovery cases. Use randomized tenant/organization scopes, never `local/local-org`; seed business records through governance paths.

For protocol changes, run the independent acceptance for the affected version in its version-named directory, such as `acceptance/world_v03/`, on a fresh isolated database built with `acceptance/isolated_db/database.py` (it only accepts the isolated acceptance stack; never the Clark-linked stack on 54350/54351). Acceptance directories of retired protocol families live in `acceptance/_retired/` and are not rerun. Unit tests do not replace independent acceptance. Report executed checks, skips, and unverified deployment boundaries separately.

## Commit & Pull Request Guidelines

Use a Conventional Commit prefix with the area as scope, as recent history does (`feat(world-capture): ...`, `fix(deploy): ...`, `docs: ...`); `git log` shows the scopes in use. Keep changes focused and preserve unrelated worktree edits. PRs should describe business behavior, contract/migration changes, validation results, and limitations. Link relevant issues. Add the `automerge` label to a PR that may land as soon as every check passes: `.github/workflows/automerge.yml` then squash-merges it and reruns its workflows on `main`, but only after `scripts/automerge_gate.py` finds a verification record for the current head from someone with write access (a PR comment with `<!-- verified-head: <sha> -->`) and, for a PR that changes migrations, that the branch already contains the current `main`; `CLAUDE.md` has the details. Leave the label off when a person should look first.

## Security & Governance

Never print or commit credentials, `.runtime-acceptance/`, or raw acceptance artifacts. API/Worker database roles must remain distinct from migration owners. Preserve protocol-specific semantics, immutable versions, current authorization, and atomic business/audit/receipt writes.
