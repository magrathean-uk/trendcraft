# Explain it

The ten questions a sceptical technical reviewer is most likely to ask about this build. Each has a three-sentence answer and the exact place to open. Each line range names, in backticks, the function or text it lands on, and `./check.sh` fails if the range no longer contains it (`checks/explain_it_pointers.py`).

For the full picture first, read `docs/how-it-works.md`. For the database rules in depth, read `docs/database.md`.

---

## 1. What stops customer A seeing customer B's data if the app has a bug?

The database does: every customer table has forced row-level security with one policy for the app's login, so a row is visible only when its `customer_id` equals the customer set for the current transaction. That customer is set from the caller's own membership row, read inside the same transaction, and never from anything the browser sends. A query that forgets to filter, or asks for another customer's ID, still gets only A's rows; the app would have to set the wrong customer, or switch role, to leak, and it does neither on the customer path.

Open:
- `migrations/0002_isolation.sql` lines 10-12 (`current_customer_id`, the shared helper) and lines 35-39 (`customers_customer_isolation`, the policy and grants on `customers`; every customer table repeats them).
- `app/db.py` lines 94-133 (`identify_user_in_transaction` and `customer_request`: the customer comes from membership only).
- `app/data.py` lines 5-7 (`never filter on customer_id`, the rule for customer queries).

## 2. How do you know the tests are not vacuous?

Every per-table isolation test first proves, through the owner connection, that customer B really has rows in that table, so "A sees none of B's rows" can never pass on an empty table. The build check has 64 deliberately broken copies of the database (a dropped policy, an open policy through an inherited role, a widened expression, a stray grant and so on), and the suite fails unless the check names each one. The route test reads the app's live list of routes, and any route that is neither on the public list nor covered by an isolation case fails the build.

Open:
- `tests/test_db_isolation.py` lines 93-102 (`b_has_rows`, run before every per-table test).
- `tests/test_build_check.py` lines 11-201 (`test_the_build_check_names_each_defect`, after the list of defects it runs).
- `tests/test_routes.py` lines 380-393 (`test_route_is_public_or_isolated`: an uncovered route fails).

## 3. What happens on a pooled connection?

Both request settings are made "for this transaction only", so they vanish when the request's transaction ends, and the shared helper uses `nullif` so that the empty value a reused connection holds means "no customer, no rows" rather than an error. On top of that, the pool cleans every connection as it is returned: it drops any role and every setting, checks the connection is acting as `portal_app` again, and throws it away if not. Tests prove both on the same database backend process: customer A then an unassigned user sees nothing, and a connection deliberately left as `portal_ops` with a customer set comes back plain.

Open:
- `migrations/0002_isolation.sql` lines 5-12 (`nullif`, and why it is there).
- `app/db.py` lines 63-72 (`reset_connection_on_return`).
- `tests/test_db_isolation.py` lines 289-308 (`test_unassigned_user_after_a_member_on_the_same_pooled_connection_sees_nothing`) and lines 336-356 (`test_the_pool_hands_back_plain_portal_app_connections`).

## 4. Why not filter in the application?

Filtering in the application means every query, now and in future, must remember the right `WHERE customer_id = ...`, and one forgotten condition leaks a whole table. With row-level security the filter is applied by the database to every query on every customer table, including queries nobody has written yet, so the app's queries are deliberately written without it. The isolation tests then connect as the real app login and ask outright for B's rows, rows that are not A's, and everything, and check A gets exactly its own count.

Open:
- `app/data.py` lines 5-7 (`never filter on customer_id`) and lines 63-96 (`_read_orders_with_product_names` joins each order to its own lines and products using customer keys).
- `tests/test_db_isolation.py` lines 104-116 (`test_customer_a_reads_none_of_customer_bs_rows`).

## 5. What if someone adds a table and forgets the policy?

The build check treats every table in every user schema as a customer table unless it is on a short, schema-qualified allow-list of four (plus the migration record). It fails, naming the table, if row-level security is off or not forced, if the table has no policy, or if it lacks the one pinned customer policy for every command. The isolation tests discover the customer tables from the database catalogue at run time with the same rule, so a new table is tested without anyone editing a list, and both run in `./check.sh`, the gate before every commit and every deployment.

Open:
- `checks/build_check.py` lines 12-17 (`ALLOW_LIST` and the pinned expression), lines 92-95 (`customer_tables`) and lines 136-158 (`every_customer_table_has_the_customer_policy_for_portal_app`, after the forced and any-policy rules).
- `tests/test_db_isolation.py` lines 18-28 (`customer_tables_from_catalogue`).
- `check.sh` line 88 (`checks.build_check`, on a fresh database) and line 94 (`pytest`, every suite but the browser one).

## 6. How does staff see everything without BYPASSRLS?

There is a third role, `portal_ops`, which cannot log in and has its own named policy on each table allowing all rows; it is a normal policy, not a bypass. The app's login is granted `portal_ops` "without inherit, with set", which means it gets none of that role's rights unless it explicitly switches, and the app switches only with `SET LOCAL ROLE`, which ends with the transaction. Staff pages do that switch only after checking the staff flag, and the build check fails if any portal role is a superuser, has BYPASSRLS or the wrong role settings, or if anyone inherits `portal_ops`.

Open:
- `app/cli.py` lines 40-50 (`NOSUPERUSER NOBYPASSRLS`, how the roles are created) and lines 64-66 (`INHERIT FALSE, SET TRUE`, the grant).
- `migrations/0002_isolation.sql` lines 35-39 (`customers_ops_all`, beside the customer policy).
- `app/db.py` lines 170-191 (`switch_to_ops_role`, `staff_transaction`, `ops_transaction`).
- `checks/build_check.py` lines 197-236 (`portal_memberships_are_only_the_explicit_switch_to_ops` and the role settings) and lines 291-299 (`no_portal_role_is_superuser_or_bypasses_row_level_security`).

## 7. What does the audit log record, and why not names or IP addresses?

Each row holds the time, the event (refused tenant, unassigned visit, detail not found, staff assign, simulate change, sync; refused staff-page visits use the staff event with their own outcome), the outcome, tenant ID, object ID, customer, the route pattern and the ID as typed, cut at 200 characters; the app login can add rows but not read them, and each is written in its own transaction after the request so a failed request cannot erase it. The tenant and object IDs are enough to identify the account in Microsoft's own sign-in logs, which already hold names and addresses, so copying them here would add personal data to protect without adding anything the portal needs. "Detail not found" rows are classified only on the staff page, at display time, as another customer's record, an unknown ID or the person's own record, so probing is visible to staff and invisible to the prober.

Open:
- `migrations/0001_tables.sql` lines 137-148 (`CREATE TABLE audit`: no name, email or address column).
- `app/db.py` lines 207-227 (`write_audit` and `insert_audit`) and lines 239-248 (`classify_not_found`, for staff).
- `tests/test_audit.py` lines 28-55 (`test_audit_row_survives_a_rolled_back_request_transaction`, then the control case that loses it) and lines 76-80 (`test_audit_keeps_no_names_emails_or_addresses`).

## 8. How are secrets handled?

There are no secrets in the repository: locally, `check.sh` invents fresh random database passwords on every run, and on Azure each password is generated once and kept in Key Vault, with each app able to read two secrets through Key Vault references: its own `portal_app` connection string and its own sign-in client secret. The owner connection string used for migrations stays in Key Vault: `infra/deploy.sh` reads it at run time on the operator's Mac and hands it, in the environment, only to the wait, migrate and build-check commands; it is never printed and the running app never holds it. The infra scripts mask anything ID-shaped in their own output, and anything a real run passes on from a tool also loses connection strings, host names, addresses and every resource name built from the prefix (`redact` in `infra/lib.sh`), the allow-list is never logged, and an error page shows no detail; the server log gets the error type and the request path.

Open:
- `check.sh` line 59 (`new_password`, random passwords per run) and lines 77-78 (`new_password`, used for both logins).
- `infra/deploy.sh` lines 59-61 (`never printed`) and lines 236-263 (`OWNER_DATABASE_URL`, held only by the subshell that waits, migrates and runs the build check).
- `infra/README.md` lines 99-100 (`Key Vault`: what it holds and the app's two readable secrets).
- `app/main.py` lines 2166-2175 (`generic_server_error` logs the error type and page path, then serves a generic error page).

## 9. What would you change for production?

First, the app would reach the database with a managed identity instead of a password, and staff pages and the sync would use a separate login the customer-facing app does not hold, so that code inside the app could not switch to `portal_ops` at all. Second, the sync would move out of the web process into its own job, and the database, app plan and region would gain redundancy, private networking and deployment slots. The README's limits table lists each item with what exists today and what the production target is.

Open:
- `README.md`, section "Prototype today, production target".
- `app/db.py` lines 170-191 (`switch_to_ops_role`: today's shared login and the per-transaction role switch).
- `docs/database.md` lines 17-23 (`Known limit`: a session-wide switch, and what contains it).

## 10. What did the AI get wrong?

The most serious mistakes were in the safety net itself: the first build check passed when a customer table's policy was dropped, ignored policies reaching the app login through another role, and the write-isolation test could not see an over-open update or delete policy. All three were found by an independent review that deliberately broke the database to see whether the checks noticed, and each fix came with a broken copy the check must now catch. The defects found and recorded during the build, with how each was caught, are in `docs/ai-mistakes.md`, including smaller ones such as a wrong permission ID written from memory and a summary of changes that named other customers' records.

Open:
- `docs/ai-mistakes.md` lines 15-19 (`The build check passed when`, the isolation mistakes found by review).
- `docs/ai-mistakes.md` lines 7-8 (`The UUID check`, and the permission ID).
