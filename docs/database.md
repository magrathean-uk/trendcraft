# How the database keeps customers apart

The portal holds several client firms' data in the same tables. The database itself, not the Python code, decides which rows each request may see. This page explains how, without needing to read SQL.

## Migrations

Schema changes are numbered SQL files in `migrations/`, applied once each, in order, forward only, as `portal_owner` (`python -m app.cli migrate`). An applied file is never edited.

| File | What it does |
|---|---|
| `0001_tables.sql` | Creates every table, with keys that tie each child row to its own customer. |
| `0002_isolation.sql` | Switches on forced row-level security everywhere and writes the policies, the shared `current_customer_id()` function and the permissions. |
| `0003_several_memberships.sql` | Lets a person hold several customers and stores which one they are working in, tied to their own memberships. |
| `0004_contractor_mark.sql` | Adds the contractor mark on each user row and its audit event. |
| `0005_directory_profiles.sql` | Adds directory names and portraits to `people`. |
| `0006_user_status.sql` | Adds staff-controlled disabled status to `app_users`. |

## Three roles

A role is a database login or permission set.

| Role | What it is | What it may do |
|---|---|---|
| `portal_owner` | Owns the tables. Used by `migrate`, `reset` and `grant-staff` from a user's machine, by the migration and build-check steps of `infra/deploy.sh`, and by the tests and the build check locally. The running app never holds its password. | Change the schema. Even it sees no customer rows unless it deliberately switches to `portal_ops`; it can read the migration record. |
| `portal_app` | The web app's login. Owns nothing, is not a superuser and cannot bypass row-level security. | Read customer tables (only the current customer's rows), read the sync stamp (never the counts or the list of changes), add audit rows (never read them), record its own sign-in, read its own memberships and change its own chosen customer (only to one of those memberships). It belongs to no role except `portal_ops`, and that one without its rights. |
| `portal_ops` | Cannot log in. `portal_app` and `portal_owner` may switch to it for one transaction at a time, but never get its rights by default. | Read and write every customer's rows. Used by staff pages, the sync job and the reset. |

The switch is always written `SET LOCAL ROLE portal_ops`. "Local" means it ends with the transaction, so a pooled connection is never handed to the next request still acting as `portal_ops`.

### Known limit: a session-wide switch is possible

Because `portal_app` is allowed to switch to `portal_ops` at all, PostgreSQL also lets it switch for the whole session (`SET ROLE portal_ops` outside a transaction). That is how the permission works, not something a policy can forbid. What keeps it safe:

- The app never does it. Every switch in the code is `SET LOCAL ROLE` inside a transaction (`switch_to_ops_role` in `app/db.py`, and the staff and sync paths that call it).
- The connection pool cleans every connection as it comes back (`reset_connection_on_return` in `app/db.py`): it drops any role and every setting, checks the connection is acting as its own login again, and throws it away if not. A test switches role and sets a customer for a whole session, returns the connection, borrows it again on the same backend and finds plain `portal_app` with no customer.
- The remaining exposure is code running inside the app process itself, which could do the same switch on purpose. In a production build the staff and sync work would use a separate login that the customer-facing app does not hold.

## Row-level security and the one policy expression

Every table has row-level security switched on and forced. "Forced" means it applies even to the table's owner. Every customer table has a `customer_id` column and exactly one rule (a policy) for `portal_app`, covering reading, adding, changing and deleting alike:

> a row is visible, and may be written, only when its `customer_id` equals `current_customer_id()`.

`current_customer_id()` is one small shared function: it reads the per-transaction setting `app.customer_id` and turns it into an ID. Every customer table uses the same function, so there is exactly one place to get it right, and the build check confirms that the customer policy on every customer table calls it and that the function's body, language, security, volatility and settings have not changed.

Permissive policies add up: if a second one applied to `portal_app` on a customer table, a row would be visible when either one allowed it. That includes a policy written for everyone (`PUBLIC`) and one written for any role `portal_app` inherits from. So the build check fails on any other policy that reaches `portal_app` by any of those routes (restrictive ones too, to stay strict), and on `portal_app` belonging to any role other than `portal_ops`, which it may switch to but does not inherit.

### Why `nullif` matters

The function's body is `nullif(current_setting('app.customer_id', true), '')::uuid`.

- On a brand-new connection, an unset setting reads as nothing (`NULL`), which matches no rows. Good.
- But once any transaction on that connection has set the value, PostgreSQL remembers the setting's name. In every later transaction on that pooled connection, an unset value reads as an empty string `''`, not `NULL`.
- Turning `''` into an ID is an error. Without `nullif`, an unassigned user's request landing on a connection a customer used earlier would crash with a 500 instead of simply seeing nothing.
- `nullif(x, '')` turns the empty string back into `NULL`, so "no customer" always means "no rows, no error". The test suite checks this on the same backend process, and fails if `nullif` is removed.

The other user-scoped tables use a second setting, `app.user_key` (tenant ID and object ID joined by a colon): a user can read only their own `app_users` row and their own `membership` rows.

## Several customers per person, one at a time

A person may hold memberships of several customers: `membership` has one row per (person, customer), and only staff, as `portal_ops`, add or remove them. `portal_app` can read its own rows and nothing else; it cannot add, change or delete one.

The customer a person is working in is stored in the database, on their own user row (`app_users.chosen_customer_id`), and nowhere else: not in a cookie, header, query string or form. A foreign key pairs that column with the same person's own membership row, so the database itself refuses any customer the person has no membership for, whatever the browser sends, and clears the choice when staff remove that membership.

In more detail (`migrations/0003_several_memberships.sql`):

- `app_users.chosen_customer_id` is the one column of its own row that `portal_app` may change, besides "last seen". The existing policy limits it to its own row; the foreign key `(user_id, chosen_customer_id) -> membership (user_id, customer_id)` limits the value to one of that person's own memberships. The check runs inside the database (foreign-key checks are not filtered by row-level security), so it holds even if the app's own check were removed; a test removes the app's check and the database still refuses.
- The foreign key is `ON DELETE SET NULL (chosen_customer_id)`: when staff remove the membership a person has chosen, the database clears that one column in the same statement. The choice can never point at a customer the person no longer holds.
- `current_customer_id()` and every customer-table policy are unchanged: one customer per transaction. A person with two memberships sees exactly one customer's rows in any request, never both.
- A staff change to a person's memberships (or contractor mark) first locks that person's `app_users` row, the row each of their requests locks first (the upsert that records the visit), and keeps it until the change commits. So a removal waits for a request already using that customer, a request that starts meanwhile waits and then sees the removal, and two Admin saves for one person run one after the other, each starting from what the other saved. Each change's audit rows are written in the same transaction, so a change and its record commit together; a refusal is still written in its own transaction, so a rolled-back request never takes it with it.
- The switcher reads each organisation's name in one statement that also checks the membership, so a name is never read after that membership was removed.
- Migrations from `0003` on run with a five-second `lock_timeout`; those that touch the access tables (`0003`, `0004`) lock them first in a live request's order (`app_users`, then `membership`, then `audit`, as each needs): an upgrade waits for running requests instead of deadlocking with them, and fails cleanly, changing nothing, if one holds a lock too long. A release whose schema change the old code cannot run on is deployed with the web app stopped (`infra/deploy.sh --stop-app`, see `infra/README.md`).
- The switch is a form post to `/switch` naming a customer ID. The request transaction stores it with an `UPDATE` of the person's own row; a customer they hold no membership for is refused (the not-found page), and both the switch and the refusal are audit rows.
- The upgrade keeps every existing membership: the key widens from the person to (person, customer), and every chosen customer starts empty, so each person lands, as before, in their one membership.

## The contractor mark

Each user row carries `app_users.kind`: `member` (the default, and what every user before `migrations/0004_contractor_mark.sql` became) or `contractor`, an outside person staff have given access to chosen customers. A check constraint refuses any other value, and the column cannot be empty.

The mark grants nothing. It appears in no policy and no access decision; the customers a contractor sees are exactly their memberships, as for anyone else, and marking or unmarking someone changes no row they can read (a test compares every customer table, read through the person's own request, before and after).

- `portal_app` reads its own mark through its own-row policy and never anyone else's. It holds no INSERT or UPDATE grant on `kind`, so it cannot set or change the mark, its own or anyone's; the build check's list of what `portal_app` may write is unchanged.
- Only `portal_ops` sets it: staff on the Admin page (the Contractor tick box, saved with the customers) or a user running `python -m app.cli mark-contractor` / `unmark-contractor`. Each change is a "contractor mark" audit row.

## Account status

Staff can disable an account without removing its memberships. Disabled accounts cannot use protected pages or obtain a new password session; audit rows still contain no names.

## Directory names and portraits

`migrations/0005_directory_profiles.sql` adds five columns to `people`: the directory tenant and object ID, the display name, and the portrait with its type. Checks in the database keep them consistent: the identity and name are set together or not at all, and a portrait needs an identity, is a JPEG or PNG and is at most 256 KB. `people` is a customer table, so the existing customer policy covers the new columns and a portrait is served only inside the customer's own request (`/people/{person_id}/photo`).

The portal never calls the directory while serving a page. A user copies the names and portraits from Microsoft Entra with `tools/directory_profiles.py` (`refresh`, then `import` as `portal_owner`; see [`infra/README.md`](../infra/README.md#people-directory-refresh)). Pages show the directory name where there is one and the fixture's name otherwise.

## What happens on a customer request

Everything below runs in one transaction (`customer_request` in `app/db.py`):

1. The sign-in header has already been checked. Only its tenant ID and object ID arrive here.
2. Set `app.user_key` for this transaction only.
3. Record the visit: create the user row the first time, otherwise update "last seen". This also returns the person's stored choice of customer, if any.
4. Read the user's own membership rows, earliest granted first. They are the only source of customer access on this path.
5. If there are memberships, set `app.customer_id` for this transaction only: to the stored choice when it is one of the memberships just read, otherwise to the earliest granted. Nothing the browser sends can choose the customer.
6. The page's queries run. The database filters every customer table to that customer's rows.
7. The transaction ends and both settings disappear with it.

A user with no membership never gets a customer set, so every customer table returns no rows. A user with several sees only the one set for this transaction. Another customer's record and a record that does not exist look identical: both are simply "not found".

## The audit log

The `audit` table accepts nine events: refused tenant, unassigned visit, detail not found, staff assign (each grant and each removal, one row per customer), simulate change, sync, switch customer (a switch or a refused one) contractor mark and account state. Refused staff-page visits and cross-site staff forms use the staff assign event with their own outcomes. Each row holds the time, the event, the outcome, the tenant ID, the object ID, the customer, the route pattern and the ID as typed (up to 200 characters). No names, email addresses or internet addresses are kept. Staff see the newest 12 rows.

### Why refusals have their own transaction

If something goes wrong in a request, its transaction is rolled back and everything written in it vanishes. An audit row written inside it, such as "detail not found", would vanish too, exactly when it matters most.

So a refusal's `write_audit` runs after the request transaction has finished, in its own pool checkout and transaction, as one short insert that commits immediately. The tests prove an audit row survives a rolled-back request, and include the counter-example: the same row written inside the request is lost.

Staff changes to memberships and the contractor mark write their audit rows inside the same transaction as the change (`insert_audit`), so a change and its record commit together.

`portal_app` can add audit rows but cannot read any of them. Staff read them as `portal_ops`, and each "detail not found" row is labelled at display time as "another customer's record", "unknown ID" or "own record".

## The sync and the reset

The upstream CRM and learning platform are demo data files (`demo_data/`) in two snapshots. The reconcile (`app/sync.py`) makes the customer tables match the current snapshot as `portal_ops`, records counts and a short list of changes, and moves the "last synced" time. The counts and the list of changes name records from every customer, so `portal_app` may read only the stamp columns of `sync_status` (the snapshot numbers and the time, enough for the "last updated" line and `/healthz`); the staff page reads the rest as `portal_ops` through `read_sync_report_for_staff`. A database advisory lock (a named lock held for the transaction) ensures only one reconcile runs at a time; a second one returns "already running" at once. `python -m app.cli reset` takes the same lock (waiting its turn), puts snapshot 1 back, prints how long it took and leaves users, memberships and the audit log alone.

## How we know it holds

- `checks/build_check.py` reads the database's own catalogue and fails, naming the object, if:
  - row-level security is off or not forced on any table, or a table has no policy at all;
  - a customer table lacks the one `portal_app` policy that uses the shared expression for every command, or any other policy reaches `portal_app` there (written for it, for `PUBLIC`, or for a role it inherits from);
  - `portal_app`'s policies on the four other tables differ from the expected ones;
  - `portal_app` belongs to any role but `portal_ops`, or anyone inherits `portal_ops`, or a portal role is a superuser, can bypass row-level security, or has the wrong login, create-role, create-database or replication setting (an admin-only grant held by the server's admin login is allowed; see the README's Known limits);
  - the shared function has changed, any function runs with its owner's rights (SECURITY DEFINER), a view lacks `security_invoker`, or a materialised view exists;
  - `portal_app` owns anything, can write to any table, view or sequence in any schema beyond its permitted writes (audit rows, its own sign-in and "last seen", its own chosen customer), or can read the audit log or the sync counts and changes;
  - the chosen customer is not tied by a validated `MATCH SIMPLE` foreign key to the same person's membership, with `ON DELETE SET NULL (chosen_customer_id)` (`MATCH FULL` would refuse every first sign-in, which has a user ID and no choice);
  - a foreign key into a customer table does not match `customer_id` to `customer_id` (the one exception: `customer_id` pointing at `customers`).
  The allow-list of tables not keyed on customer names each with its schema (`public.app_users` and so on), so a same-named table elsewhere counts as a customer table. Each rule has a deliberately broken copy of the database in `tests/db/test_build_check.py` that it must catch.
- `tests/db/test_db_isolation.py` connects as `portal_app` and, for every customer table found in the catalogue at run time, proves customer B has rows and then shows customer A can neither see nor change them, even with write permission temporarily granted. It also runs an UPDATE and a DELETE with no condition at all as customer A: a condition on `customer_id` would pull in the reading rule and hide a too-generous changing or deleting rule.
- `tests/db/test_memberships.py` gives one person memberships of A and B and shows, as `portal_app` on every customer table, that they see only A's rows while A is chosen and only B's after switching; that the choice cannot name a customer they do not hold (even another person's); that they cannot add, change or delete a membership, or read another person's memberships or choice; that removing the chosen membership leaves no choice behind; and that the upgrade from one membership per person keeps every membership and where each person lands.
- `tests/db/test_access_races.py` runs a staff change and the person's own request on two real connections in a fixed order and shows the change waits for the request (and the request for the change), that two overlapping Admin saves leave exactly the second, that the switcher never reads the name of a customer removed mid-read, and that an access change whose audit row fails changes nothing. `tests/db/test_memberships.py` also runs the upgrade against a request holding its user row: the migration waits instead of deadlocking, and gives up cleanly when the lock is held too long.
- `./check.sh` runs all of it on a fresh local database.
