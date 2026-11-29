# How it works

A tour of TrendCraft for someone who does not read code. Terms in bold are explained in the [glossary](#glossary); the file and function names in brackets let a reviewer check a claim and can be skipped. The database rules are in more depth in [`database.md`](database.md).

TrendCraft is one website shared by several client firms. Each firm's people sign in with their own work account and see only their own firm's orders, products, people, reports and point of contact. The firms and everything about them are invented.

1. [Signing in](#1-signing-in)
2. [What a person may see](#2-what-a-person-may-see)
3. [Where the data comes from](#3-where-the-data-comes-from)
4. [How a release reaches production](#4-how-a-release-reaches-production)
5. [The health check](#5-the-health-check)

## 1. Signing in

Microsoft handles work-account passwords through **App Service authentication**; the portal receives identity claims from it.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="img/sign-in-dark.svg">
  <img src="img/sign-in.svg" width="100%" alt="Signing in, in ten steps between the browser, App Service authentication, Microsoft Entra ID and the TrendCraft app: open the site (a public page, let through while signed out), get the sign-in page, choose Microsoft, be redirected, sign in with a work account, return with proof of sign-in, and the request reaches the app with an identity header from which it reads the tenant ID and object ID before answering with the page or a refusal.">
</picture>

*The browser opens the site and gets the sign-in page, chooses Microsoft sign-in, is sent to Microsoft Entra ID and back with proof of sign-in, and from then on App Service authentication passes each request to the app with an identity header, from which the app reads the tenant ID and object ID and answers with the page or a refusal.*

1. Someone opens https://trendcraft.hu, which reaches Azure through the Cloudflare proxy, sees the public sign-in page and chooses Microsoft. A protected page opened while signed out is sent to Microsoft by the platform (`infra/authsettings.json`), or, while the password accounts are in use, answered by the app with a sign-in-required page (status 401).
2. They sign in with their work account. The portal asks for `openid`, `profile` and `email`, and the delegated `User.Read` for their own account photo.
3. On every later request the platform adds an identity **header** holding the person's **claims**, facts Microsoft vouches for.
4. The portal uses two claims for every access decision: the **tenant ID** (which organisation's directory the account lives in) and the **object ID** (which account within it). Both are permanent IDs that do not change when a name or email address does. The first name is read for display only (`app/identity.py`, `read_identity_from_header`).
5. The header is checked strictly first: not too large, properly encoded, exactly one tenant ID and one object ID in the standard format. Anything else is refused: a missing header with status 401, an unreadable one with 403, each on a generic page, with the reason in the server log only.

**Why the header can be trusted.** Microsoft's App Service documentation ("Work with user identities in AuthN/AuthZ") says external requests cannot set these headers, so a visitor cannot send their own to pretend to be someone else. That is a property of the platform, not of this code.

**Password accounts.** Staff can also sign in without Microsoft at `/owner/sign-in`. The form is off unless its setting, `PORTAL_OWNER_AUTH`, is present; that one Key Vault value holds the owner's account and, optionally, up to four more, each with its own tenant ID and object ID, so each is a separate person to the rest of the portal. The app checks the password against a scrypt verifier, allows five failed attempts per address in 15 minutes and sets a signed cookie that lasts three hours (`app/owner_auth.py`). For the form to be reachable the platform must let requests through (`infra/sign-in.sh --owner-access`); the app itself then refuses every protected page without a valid password session or Microsoft identity, and Microsoft sign-in still works alongside it.

**The account photo.** The server uses the sign-in session's delegated `User.Read` permission to ask for the caller's own 96x96 photo. `/me/photo` returns a checked JPEG or PNG of at most 256 KB. A photo with a mismatched declared length or a missing end marker returns an empty 404 and the initial stays visible. The page adds an opaque tag derived from the session credential so the browser can tell the cached images apart after an account switch. Only the current session's tagged address allows private caching for an hour, with `Vary: Cookie`. The access token and directory identifiers stay out of the photo address. A page restored with Back checks its photo address against a fresh page before showing it.

**On a laptop** there is no Microsoft sign-in. The **local identity shim** plays invented users, switched at `/local/switch/<name>`, and `PORTAL_LOCAL_PHOTOS` stands in for their photos. Both work only when `ENV` is exactly `local`, and the app refuses to start with either on Azure (`app/identity.py`, `refuse_to_start_if_shim_is_unsafe`).

## 2. What a person may see

The app checks the identity, the organisation and the person's memberships, and sets one customer for the request's **transaction**; then the database itself, not the Python code, filters every row the page asks for.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="img/access-dark.svg">
  <img src="img/access.svg" width="100%" alt="Five steps in order: the web app reads the identity from the sign-in header or a password session, checks the tenant is on the allow-list (if not, a refusal page with status 403 and an audit row), checks the person has a membership (if not, a not yet assigned page and an audit row), sets one customer for the transaction, and PostgreSQL row-level security shows only that customer's rows, which the web app returns as the page.">
</picture>

*The web app reads the identity (from the sign-in header or a password session), refuses a tenant that is not on the allow-list (403, audit row), shows a "not yet assigned" page to a person with no membership (audit row), and otherwise sets one customer for the transaction so that row-level security returns only that customer's rows. A request that fails a step stops there. Staff pages need no membership: they check the staff flag instead.*

**Allowed organisations.** `PORTAL_ALLOWED_TENANTS` lists the organisations whose people may use the portal at all; empty means nobody. Anyone else gets the refusal page (403) and an audit row (`app/web/gate.py`, `signed_in_caller`). The list is an app setting set from the operator's own shell, never logged.

**Memberships.** Being from an allowed organisation is not enough: staff must tick, on the Admin page, which customers each person may see. Each tick is a **membership**, one per person and customer, and memberships are the only way a customer user reaches customer data. Someone signed in but not yet assigned sees a "not yet assigned" page and nothing else.

**One customer at a time.** A person with several customers, such as an adviser who works for two firms, still sees one at a time. Which one is stored on their own row in the database, never in a cookie, header or form, and a foreign key lets it name only one of their own memberships. They switch with the organisation switcher in the rail (in the account menu on a phone); the server stores the new choice only if it is one of their memberships and writes an audit row either way. A page only ever shows one customer: a live update drawn for another customer, after a switch in another tab, reloads the whole page instead of mixing the two.

**The database does the filtering.** Every customer table has **row-level security**: the database attaches a **policy** to the table that lets the app's login see or change a row only when the row belongs to the customer set for this transaction. So when the portal asks for "all orders", the database returns "this customer's orders", and a query that forgot to filter would still be filtered. The setting lasts only for the transaction, so it cannot leak to the next request on a reused connection. [`database.md`](database.md) explains the roles, the one shared policy expression and the request step by step.

### Why another customer's record looks exactly like a missing one

Order, course, person and programme links use the records' stored IDs. The database hides another customer's record, so requesting it produces the same "not found" page, byte for byte, as requesting a missing record (`app/web/errors.py`, `show_not_found`).

A failed order lookup writes a "detail not found" audit row with the address pattern and the ID as typed (up to 200 characters). Later, the staff audit page looks each such row up with full access and labels it "another customer's record", "unknown ID" or "own record" (`app/db.py`, `classify_not_found`). That is how staff can see someone probing for other customers' data without the customer-facing page ever telling the prober anything.

**Contractors.** Staff can mark a person a **contractor**, an outside person given access to chosen customers. It is a label only: it grants nothing, appears in no policy, and a contractor sees exactly their memberships, as anyone else does. The line under their name reads "Contractor".

**Staff.** Staff are people whose user row has the **staff flag**, set only by an operator command (`python -m app.cli grant-staff`), never through the website. For one transaction at a time, staff pages switch to a database role that may read every customer (`app/db.py`, `switch_to_ops_role`). Anyone else who opens a staff address gets the same "not found" page as for a missing record, and the attempt is audited. Staff forms sent from another website are refused.

**The audit log** records refusals, unassigned visits, failed lookups, staff changes, switches and syncs, without names, email or internet addresses; the event list is in [`database.md`](database.md#the-audit-log). Staff see the newest rows on the Admin page.

## 3. Where the data comes from

A real portal would copy data from a firm's sales system (a **CRM**) and its learning platform. Here those two systems are stood in for by four files of invented data, called **demo data**, in two versions called **snapshots**.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="img/data-flow-dark.svg">
  <img src="img/data-flow.svg" width="100%" alt="Data flow: two snapshots of demo data files ship in the release; the reconcile in the web app, started by a timer at start and every 30 minutes or by the staff Sync now button, makes the customer tables in PostgreSQL match the current snapshot and reads and writes the sync status table; the staff Stage next update button marks snapshot 2 as upstream in that table.">
</picture>

*The reconcile, started by the timer (at start and every 30 minutes) or by the staff "Sync now" button, reads from the sync status table which snapshot to apply, makes the customer tables match it and records the time and changes. The staff "Stage next update" button marks snapshot 2 as the upstream one.*

- **The demo data.** `demo_data/crm_snapshot_1.json` and `demo_data/learning_snapshot_1.json` hold three invented firms (two active, one dormant), their account managers, contacts, products, orders, learners, programmes and enrolments. Snapshot 2 differs in three ways: a new order appears, one order changes status, and one learner's completion changes. Every record has a fixed ID, so a saved link still works after a reset.
- **The reconcile** (`app/sync.py`, `reconcile`) reads one snapshot and makes the customer tables match it. It adds missing rows and updates changed ones parents first, and removes rows that are gone children first, so nothing ever points at a missing row. It records how many rows changed in each table, a short list of the changes, and the time. It runs as `portal_ops`, because it writes every customer's rows.
- **The sync time.** A one-row table called `sync_status` remembers which snapshot the "upstream" systems hold, which one was last applied, and when. Customers see only when the portal last synced and how long ago (in My account, and on Point of contact when it is opened about a learner's completion), and a plain "Records may be out of date" line at the top of the worksheet when the last sync is more than two hours old. The counts and the list of changes name records from every customer, so the app's login is not allowed to read those columns at all; only the staff page shows them.
- **Stage next update** (a staff button) tells the portal the upstream systems now hold snapshot 2. Customers see no change yet; the staff page says upstream has changes not yet applied, and an audit row is written.
- **Sync now** (a staff button) runs the reconcile at once: the changed order and the sync time both move.
- **The timer.** The app also runs the reconcile once when it starts and then every 30 minutes, in the background.
- **One at a time.** Every reconcile first takes a database **advisory lock**: a named lock that only one transaction can hold. If the timer or the button starts a reconcile while one is running, it reports "already running" and does nothing; the reset command waits its turn instead. That keeps the timer and the button from tripping over each other, even with several copies of the app.
- **Reset.** The operator command `python -m app.cli reset` puts snapshot 1 back and prints how long it took (the test allows up to 30 seconds; on a local database it is far quicker). Users, memberships and the audit log are left alone, so the demo users still see their customers afterwards.

No customer page changes customer data. Each customer request records the person's last-seen time, and some add an audit row.

**People names and portraits.** People shows each contact's and learner's name and portrait as held in Microsoft Entra, where the fictional people have directory profiles. An operator copies them into the database with `tools/directory_profiles.py` from the Mac; the portal never calls the directory while serving a page, and serves each portrait only inside the customer's own request. Without a directory copy, a person shows the fixture's name and no portrait ([`database.md`](database.md#directory-names-and-portraits)).

## 4. How a release reaches production

There is one environment on Azure, production, at https://trendcraft.hu. There is no pipeline: a push to `main` starts nothing. The operator runs the checks and the release by hand from the Mac.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="img/release-dark.svg">
  <img src="img/release.svg" width="100%" alt="A release in six steps from the operator's Mac: check.sh passes, the checked commit on main is named to infra/deploy.sh, which migrates and build-checks the production database through a temporary firewall rule, checks sign-in is on, uploads a zip of exactly that commit into an emptied web root and smoke-tests /healthz and /orders on the web app.">
</picture>

*After `./check.sh` passes, the operator names the checked commit on `main` to `infra/deploy.sh`, which migrates and build-checks the production database, checks that sign-in is on, uploads a zip of exactly that commit and smoke-tests that `/healthz` reports the new commit and `/orders` requires sign-in.*

1. **Check.** `./check.sh` builds a fresh database and runs the **build check** and every test suite on it, and dry-runs each infrastructure script. Nothing enforces running it; the operator states that it passed on the exact commit with `--checked-commit`.
2. **Database first.** `infra/deploy.sh` opens a temporary firewall rule for the Mac, applies any new **migration** as the owner login, runs the build check on the migrated database and removes the rule however the script ends. The owner's connection string stays in Key Vault until that moment and never reaches the running app.
3. **Upload.** It checks that sign-in is on, then uploads a zip of exactly that commit's files with the Python packages built on the Mac, into an emptied web root.
4. **Smoke test.** `/healthz` must answer "ok" with the new commit, read by the running code from a file inside the zip, so only the new code can give it; and `/orders` must still require sign-in.

[`infra/README.md`](../infra/README.md#releasing) has the commands, schema changes that need the app stopped, recovery and rollback.

## 5. The health check

`/healthz` is open without sign-in. It answers "ok" (status 200) with the seconds since the last sync and the running commit, but only when the database hands over a connection within 3 seconds, answers within a further 3 seconds, and the last sync is less than 2 hours old. Otherwise it answers "degraded" (status 503) and nothing else (`app/web/routes/health.py`, `healthz`). So it catches both "the database is down" and "the sync has stopped". During password setup it can also confirm the running app loaded the intended settings by returning a per-run revision. Every release smoke-tests it; nothing else calls it on a schedule.

The app sends no telemetry from inside itself. Errors go to the server log with the error type and the request path, never the error's message.

## Glossary

**Allow-list.** The organisations whose people may use the portal at all; anything not on it is refused.

**App Service authentication.** The Azure web hosting feature that handles Microsoft sign-in and passes identity claims to the portal.

**Audit log.** The table recording refusals, unassigned visits, failed lookups, staff changes, switches and syncs. The app and staff roles can add rows but not change or delete them.

**Build check.** `checks/build_check.py`: reads the database's own description of itself and fails, naming the object, if a safety rule is broken.

**Advisory lock.** A named database lock that only one transaction can hold, so two copies of the same job never run together.

**Canary.** A made-up word a test plants in one customer's data. If it appears on another customer's page, data has leaked.

**Claim.** One fact about the signed-in person that Microsoft vouches for, such as their tenant ID.

**Connection pool.** A few database connections kept open and lent to one request after another.

**Contractor.** A label for an outside person given access to chosen customers. It grants nothing.

**CRM.** Customer relationship management: a company's sales system. Here it is pretend.

**Customer.** One of the invented client firms. Every customer table row belongs to exactly one customer.

**Demo data.** A file of invented data used in place of a real system.

**Header.** A labelled line of information sent with a web request.

**Local identity shim.** A stand-in for Microsoft sign-in, used only on a laptop, that plays invented users.

**Membership.** One row saying a person may see one customer. A person may have several and works in one at a time.

**Migration.** A numbered SQL file that changes the database's structure, applied once, in order, never undone.

**Object ID.** The permanent ID of one account within its organisation's directory.

**Policy.** A rule attached to a table under row-level security, saying which rows a role may see or change.

**Reconcile.** Making the customer tables match a snapshot by adding, updating and removing rows.

**Role.** A database login or named set of permissions. The portal has three: `portal_owner`, `portal_app` and `portal_ops`.

**Row-level security.** A PostgreSQL feature that filters every query on a table through its policies.

**Smoke test.** A quick check straight after a release that the most basic things work.

**Snapshot.** One version of the invented upstream data. There are two.

**Staff flag.** A mark on a user row that allows the staff pages, set only by the `grant-staff` command.

**Tenant.** One organisation's directory in Microsoft Entra ID.

**Tenant ID.** The permanent ID of one organisation's directory.

**Transaction.** A group of database steps that either all happen or none do. Settings made "for this transaction only" vanish when it ends.
