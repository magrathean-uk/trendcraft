# How the database keeps customers apart

The portal holds several client firms' data in the same tables. The database itself, not the Python code, decides which rows each request may see. This page explains how, without needing to read SQL.

## Three roles

A role is a database login or permission set.

| Role | What it is | What it may do |
|---|---|---|
| `portal_owner` | Owns the tables. Used only by `migrate`, `reset` and `grant-staff` from an operator's machine or the pipeline. The running app never holds its password. | Change the schema. Even it sees no customer rows unless it deliberately switches to `portal_ops`. |
| `portal_app` | The web app's login. Owns nothing, is not a superuser and cannot bypass row-level security. | Read customer tables (only the current customer's rows), add audit rows (never read them), record its own sign-in. |
| `portal_ops` | Cannot log in. `portal_app` and `portal_owner` may switch to it for one transaction at a time, but never get its rights by default. | Read and write every customer's rows. Used by staff pages, the sync job and the reset. |

The switch is always written `SET LOCAL ROLE portal_ops`. "Local" means it ends with the transaction, so a pooled connection can never be handed to the next request still acting as `portal_ops`.

## Row-level security and the one policy expression

Every table has row-level security switched on and forced. "Forced" means it applies even to the table's owner. Every customer table has a `customer_id` column and one rule (a policy) for `portal_app`:

> a row is visible, and may be written, only when its `customer_id` equals `current_customer_id()`.

`current_customer_id()` is one small shared function: it reads the per-transaction setting `app.customer_id` and turns it into an ID. Every customer table uses the same function, so there is exactly one place to get it right, and the build check confirms both that every policy calls it and that its body has not changed.

### Why `nullif` matters

The function's body is `nullif(current_setting('app.customer_id', true), '')::uuid`.

- On a brand-new connection, an unset setting reads as nothing (`NULL`), which matches no rows. Good.
- But once any transaction on that connection has set the value, PostgreSQL remembers the setting's name. In every later transaction on that pooled connection, an unset value reads as an empty string `''`, not `NULL`.
- Turning `''` into an ID is an error. Without `nullif`, an unassigned user's request landing on a connection a customer used earlier would crash with a 500 instead of simply seeing nothing.
- `nullif(x, '')` turns the empty string back into `NULL`, so "no customer" always means "no rows, no error". The test suite checks this on the same backend process, and fails if `nullif` is removed.

The other user-scoped tables use a second setting, `app.user_key` (tenant ID and object ID joined by a colon): a user can read only their own `app_users` row and their own `membership` row.

## What happens on a customer request

Everything below runs in one transaction (`customer_request` in `app/db.py`):

1. The sign-in header has already been checked. Only its tenant ID and object ID arrive here.
2. Set `app.user_key` for this transaction only.
3. Record the visit: create the user row the first time, otherwise update "last seen".
4. Read the user's own membership row. This is the only source of access.
5. If there is a membership, set `app.customer_id` to that customer for this transaction only. Nothing the browser sends can choose the customer.
6. The page's queries run. The database filters every customer table to that customer's rows.
7. The transaction ends and both settings disappear with it.

A user with no membership never gets a customer set, so every customer table returns no rows. Another customer's record and a record that does not exist look identical: both are simply "not found".

## Why audit rows have their own transaction

If something goes wrong in a request, its transaction is rolled back and everything written in it vanishes. An audit row written inside it, such as "detail not found", would vanish too, exactly when it matters most.

So `write_audit` runs after the request transaction has finished, on a separate connection, as one short insert that commits immediately. The tests prove an audit row survives a rolled-back request, and include the counter-example: the same row written inside the request is lost.

`portal_app` can add audit rows but cannot read any of them. Staff read them as `portal_ops`, and each "detail not found" row is labelled at display time as "another customer's record", "unknown ID" or "own record".

## The sync and the reset

The upstream CRM and learning platform are fixture files in two snapshots. The reconcile (`app/sync.py`) makes the customer tables match the current snapshot as `portal_ops`, records counts and a short list of changes, and moves the "last updated" stamp. A database advisory lock (a named lock held for the transaction) ensures only one reconcile runs at a time; a second one returns "already running" at once. `python -m app.cli reset` puts snapshot 1 back in well under a second and leaves users, memberships and the audit log alone.

## How we know it holds

- `checks/build_check.py` reads the database's own catalogue and fails, naming the object, if row-level security is off or not forced anywhere, a table has no policy, a customer policy differs from the shared expression, the shared function has changed, a function runs with its owner's rights (SECURITY DEFINER), a view lacks `security_invoker`, a materialised view exists, `portal_app` owns anything or can write beyond its two tables, a portal role can bypass row-level security, or a single-column foreign key points into a customer table.
- `tests/test_db_isolation.py` connects as `portal_app` and, for every customer table found in the catalogue at run time, proves customer B has rows and then shows customer A can neither see nor change them, even with write permission temporarily granted.
- `./check.sh` runs all of it on a fresh local database.
