# Decisions

One line per decision, newest last. Date, decision, reason.

- 25/11/26: Flat layout: `app/` (main, identity, db, data, sync, cli), `migrations/`, `fixtures/`, `checks/`, `tests/`, `infra/`, `docs/`. Keeps the source under 25 files.
- 25/11/26: Plain SQL migration files applied in name order by `app/cli.py`; no migration framework. Fewer moving parts to explain.
- 25/11/26: Local development uses Homebrew PostgreSQL 18; Azure uses Flexible Server 16 or later. Same roles and migrations.
- 25/11/26: Pinned dependency versions in `requirements.txt`; test-only tools in `requirements-dev.txt`.
