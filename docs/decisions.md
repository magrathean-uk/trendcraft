# Decisions

One line per decision, newest last. Date, decision, reason.

- 25/11/26: Flat layout: `app/` (main, identity, db, data, sync, cli), `migrations/`, `fixtures/`, `checks/`, `tests/`, `infra/`, `docs/`. Keeps the source under 25 files.
- 25/11/26: Plain SQL migration files applied in name order by `app/cli.py`; no migration framework. Fewer moving parts to explain.
- 25/11/26: Local development uses Homebrew PostgreSQL 18; Azure uses Flexible Server 16 or later. Same roles and migrations.
- 25/11/26: Pinned dependency versions in `requirements.txt`; test-only tools in `requirements-dev.txt`.
- 25/11/26: Gunicorn runs the `uvicorn-worker` package (`uvicorn_worker.UvicornWorker`); `uvicorn.workers` is deprecated in the pinned uvicorn.
- 25/11/26: Microsoft Graph permission IDs for openid, profile and email were read from Graph itself; the app registration script re-checks them on every run and stops on a mismatch.
- 25/11/26: Identity IDs must be hyphenated UUIDs (nil refused); the sign-in header is capped at 32768 characters and 300 claims; conflicting duplicate claims, including long against short names, are refused.
- 25/11/26: Local shim format `label=tenant:object:first;...`, switched by a cookie through a route that exists only when the shim is on; a malformed setting stops the app starting.
- 25/11/26: A missing sign-in header gives 401 and any other identity failure 403, each with a generic page; the reason code goes to the log only.
- 25/11/26: The experiment app alone sets PORTAL_EXPERIMENT=1 to show claim types (never values) and return the caller's own header for the test fixture; removed when the real routes land.
- 25/11/26: Infra scripts mask anything UUID-shaped in error output, discard the output of state-changing az calls and pass secrets only through private temporary files.
- 25/11/26: Teardown deletes only a resource group carrying the experiment or portal tag.
