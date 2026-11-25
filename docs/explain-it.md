# Explain it

The ten questions a sceptical technical reviewer is most likely to ask about this build. Each has a three-sentence answer and the exact place to open. Line numbers are for the files as they are on the branch this document was written on; if a file has changed, search for the function or policy name given beside it.

For the full picture first, read `docs/how-it-works.md`. For the database rules in depth, read `docs/database.md`.

---

## 1. What stops customer A seeing customer B's data if the app has a bug?

The database does: every customer table has forced row-level security with one policy for the app's login, so a row is visible only when its `customer_id` equals the customer set for the current transaction. That customer is set from the caller's own membership row, read inside the same transaction, and never from anything the browser sends. A query that forgets to filter, or asks for another customer's ID, still gets only A's rows; the app would have to set the wrong customer, or switch role, to leak, and it does neither on the customer path.

Open:
- `migrations/0002_isolation.sql` lines 5-12 (the shared `current_customer_id()` helper) and lines 33-39 (the policy and grants on `customers`; every customer table repeats them).
- `app/db.py` lines 84-113 (`identify_user_in_transaction` and `customer_request`: the customer comes from membership only).
- `app/data.py` lines 5-7 (the rule that customer queries never name a customer).

## 2. How do you know the tests are not vacuous?

Every per-table isolation test first proves, through the owner connection, that customer B really has rows in that table, so "A sees none of B's rows" can never pass on an empty table. The build check has 32 deliberately broken copies of the database (a dropped policy, an open policy through an inherited role, a widened expression, a stray grant and so on), and the suite fails unless the check names each one. The route test reads the app's live list of routes, and any route that is neither on the public list nor covered by an isolation case fails the build.

Open:
- `tests/test_db_isolation.py` lines 95-103 (`b_has_rows`, run before every per-table test).
- `tests/test_build_check.py` lines 9-112 (the list of defects and the test that each one is caught).
- `tests/test_routes.py` lines 183-194 (`test_route_is_public_or_isolated`: an uncovered route fails).

## 3. What happens on a pooled connection?

Both request settings are made "for this transaction only", so they vanish when the request's transaction ends, and the shared helper uses `nullif` so that the empty value a reused connection holds means "no customer, no rows" rather than an error. On top of that, the pool cleans every connection as it is returned: it drops any role and every setting, checks the connection is acting as `portal_app` again, and throws it away if not. Tests prove both on the same database backend process: customer A then an unassigned user sees nothing, and a connection deliberately left as `portal_ops` with a customer set comes back plain.

Open:
- `migrations/0002_isolation.sql` lines 5-12 (why `nullif` is there).
- `app/db.py` lines 51-61 (`reset_connection_on_return`).
- `tests/test_db_isolation.py` lines 290-308 (A, then an unassigned user, on one pooled connection) and lines 323-343 (the pool hands back plain `portal_app`).

## 4. Why not filter in the application?

Filtering in the application means every query, now and in future, must remember the right `WHERE customer_id = ...`, and one forgotten condition leaks a whole table. With row-level security the filter is applied by the database to every query on every customer table, including queries nobody has written yet, so the app's queries are deliberately written without it. The isolation tests then connect as the real app login and ask outright for B's rows, rows that are not A's, and everything, and check A gets exactly its own count.

Open:
- `app/data.py` lines 5-7 (the rule) and lines 59-67 (`read_orders`: no customer condition at all).
- `tests/test_db_isolation.py` lines 106-117 (`test_customer_a_reads_none_of_customer_bs_rows`).

## 5. What if someone adds a table and forgets the policy?

The build check treats every table in every schema as a customer table unless it is on a short, schema-qualified allow-list of four (plus the migration record). It fails, naming the table, if row-level security is off or not forced, if the table has no policy, or if it lacks the one pinned customer policy for every command. The isolation tests also discover the customer tables from the database catalogue at run time, so a new table is tested without anyone editing a list, and both run on every pull request.

Open:
- `checks/build_check.py` lines 11-17 (the allow-list and the pinned expression), lines 62-64 (`customer_tables`) and lines 106-128 (the three rules).
- `tests/test_db_isolation.py` lines 17-31 (the table list read from `pg_class`).
- `.github/workflows/ci.yml` lines 52-53 (`./check.sh` on every pull request).

## 6. How does staff see everything without BYPASSRLS?

There is a third role, `portal_ops`, which cannot log in and has its own named policy on each table allowing all rows; it is a normal policy, not a bypass. The app's login is granted `portal_ops` "without inherit, with set", which means it gets none of that role's rights unless it explicitly switches, and the app switches only with `SET LOCAL ROLE`, which ends with the transaction. Staff pages do that switch only after checking the staff flag, and the build check fails if any portal role is a superuser, has BYPASSRLS, or inherits `portal_ops`.

Open:
- `app/cli.py` lines 39-49 (roles created with `NOSUPERUSER NOBYPASSRLS`) and lines 63-65 (the grant with `INHERIT FALSE, SET TRUE`).
- `migrations/0002_isolation.sql` lines 35-39 (the customer policy and the `portal_ops` policy side by side).
- `app/db.py` lines 120-141 (`switch_to_ops_role`, `staff_transaction`, `ops_transaction`).
- `checks/build_check.py` lines 191-200 (no superuser or BYPASSRLS; nobody inherits `portal_ops`).

## 7. What does the audit log record, and why not names or IP addresses?

Each row holds the time, the event (refused tenant, unassigned visit, detail not found, staff assign, simulate change, sync), the outcome, tenant ID, object ID, customer, the route pattern and the ID as typed; the app login can add rows but not read them, and each is written in its own transaction after the request so a failed request cannot erase it. The tenant and object IDs are enough to identify the account in Microsoft's own sign-in logs, which already hold names and addresses, so copying them here would add personal data to protect without adding anything the portal needs. "Detail not found" rows are classified only on the staff page, at display time, as another customer's record, an unknown ID or the person's own record, so probing is visible to staff and invisible to the prober.

Open:
- `migrations/0001_tables.sql` lines 135-149 (the audit table: no name, email or address column).
- `app/db.py` lines 148-161 (`write_audit`) and lines 187-203 (classification for staff).
- `tests/test_audit.py` lines 28-55 (the row survives a rolled-back request; the control case loses it) and lines 69-72 (the exact column list).

## 8. How are secrets handled?

There are no secrets in the repository: locally and in CI, `check.sh` invents fresh random database passwords on every run, and on Azure each password is generated once and kept only in Key Vault, with each app able to read only its own `portal_app` connection string through a Key Vault reference. The owner password used for migrations lives only as a GitHub environment secret and reaches only the migration job; the running app never holds it, and GitHub reaches Azure through OIDC with no stored password at all. Nothing prints IDs or secrets: the infra scripts mask anything ID-shaped, the allow-list is never logged, and an error page shows no detail.

Open:
- `check.sh` lines 48 and 66-67 (random passwords per run).
- `.github/workflows/deploy.yml` lines 5-9 (the rules) and lines 88-91 (the only step given the owner password).
- `infra/README.md` lines 138-147 (Key Vault, the app's one readable secret, where the passwords live).
- `app/main.py` lines 480-485 (the generic error page; only the error type is logged).

## 9. What would you change for production?

First, the app would reach the database with a managed identity instead of a password, and staff pages and the sync would use a separate login the customer-facing app does not hold, so that code inside the app could not switch to `portal_ops` at all. Second, the sync would move out of the web process into its own job, and the database, app plan and region would gain redundancy, private networking and deployment slots. The README's limits table lists each item with what exists today and what the production target is.

Open:
- `README.md`, section "Prototype today, production target".
- `app/db.py` lines 120-141 (today's shared login and the per-transaction role switch).
- `docs/database.md` lines 17-23 (the known limit of a session-wide switch, and what contains it).

## 10. What did the AI get wrong?

The most serious mistakes were in the safety net itself: the first build check passed when a customer table's policy was dropped, ignored policies reaching the app login through another role, and the write-isolation test could not see an over-open update or delete policy. All three were found by an independent review that deliberately broke the database to see whether the checks noticed, and each fix came with a broken copy the check must now catch. Every real defect, with how it was caught, is listed in `docs/ai-mistakes.md`, including smaller ones such as a wrong permission ID written from memory and a summary of changes that named other customers' records.

Open:
- `docs/ai-mistakes.md` lines 15-19 (the isolation mistakes found by review).
- `docs/ai-mistakes.md` lines 7-8 (the ID check and the permission ID).
