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
- 25/11/26: One shared SQL helper `current_customer_id()` (STABLE, SECURITY INVOKER, inlinable) holds the nullif expression; the build check pins its exact body and requires every customer policy to equal exactly `(customer_id = current_customer_id())`, so `... OR true` is caught.
- 25/11/26: `customers` is keyed on `customer_id` itself; a single-column foreign key is allowed only from `customer_id` to `customers.customer_id`; every other reference into a customer table is composite.
- 25/11/26: Users are keyed by a stored generated `user_key` ("tenant:object") compared as text with `app.user_key`, so an unset or empty setting matches nothing without casts.
- 25/11/26: `portal_owner` also holds `portal_ops` (INHERIT FALSE, SET TRUE), so reset and grant-staff run under forced row-level security like everything else; the owner alone reads no rows.
- 25/11/26: Migration bookkeeping table has forced row-level security and an owner-only policy; `portal_app` has no grant on it.
- 25/11/26: The build check also fails on any portal role with superuser or BYPASSRLS and on any inherited `portal_ops` grant.
- 25/11/26: Report metrics are computed from enrolments at query time; no stored metrics table or view.
- 25/11/26: Upstream state lives in `sync_status` (upstream and applied snapshot, time, counts, last diff).
- 25/11/26: Write-isolation tests grant write privileges inside a rolled-back superuser transaction, then `SET LOCAL ROLE portal_app`, so the policy is what is tested.
- 25/11/26: Fictional firms Larkspur & Vane Logistics, Ferncastle Assurance and Brindlemoor Foods (dormant); a web search found no company with these names. Phone numbers in the 020 7946 0xxx drama range.
- 25/11/26: Any policy reaching `portal_app` on a customer table, directly or through an inherited role, other than the one pinned FOR ALL customer policy fails the build check, restrictive and duplicate policies included.
- 25/11/26: The unqualified write test sets `customer_id` to a constant rather than to itself; `SET col = col` pulls in the read policy and hid an open update policy.
- 25/11/26: `portal_app` may read only the stamp and snapshot columns of `sync_status`; counts and the change summary are staff-only.
- 25/11/26: The connection pool resets role and all settings when a connection is returned, and discards it if it is not back to the app login.
- 25/11/26: The build-check allow-list is schema-qualified to `public`; the migration bookkeeping table is a separate, owner-only exception.
- 25/11/26: One user-assigned managed identity per environment, each federated to its own GitHub environment, so the automatic test job cannot deploy to prod around the approval gate. No extra Entra app registration for the pipeline.
- 25/11/26: Each app's identity may read only its own database address secret in Key Vault, never the owner or admin strings.
- 25/11/26: Connection strings are generated once and kept in Key Vault, so every script is safe to re-run.
- 25/11/26: The Azure database admin is not a superuser, so roles are created by `infra/azure_bootstrap.py` rather than `app/cli.py bootstrap`.
- 25/11/26: The availability alert fires on one failed location within five minutes; retries damp blips.
- 25/11/26: Resource names come from one masked secret, so workflow logs never show them.
- 25/11/26: Prod migration and prod deployment stay separate jobs, as specified; each prod release therefore asks for two approvals. GitHub's Azure sign-in is tied to the environment, so both jobs must name it.
- 25/11/26: Actions are pinned by commit hash; the CI database container matches the Azure major version (18).
- 25/11/26: CI runs `./check.sh` with nothing preset, exactly as on a fresh clone.
