# How it works

TrendCraft is a training portal shared by several client firms. Users can access orders, courses, people and reports for the customers assigned to them. The demonstration environment uses fictional customer data.

1. [Signing in](#1-signing-in)
2. [What a person may see](#2-what-a-person-may-see)
3. [Where the data comes from](#3-where-the-data-comes-from)
4. [How a release reaches production](#4-how-a-release-reaches-production)
5. [The health check](#5-the-health-check)

## 1. Signing in

This flow starts at the portal home page. An existing session proceeds to the tenant and access checks. A signed-out user can choose Microsoft or, when configured, **Admin sign in**.

```mermaid
flowchart TD
    A([Open the portal home page]) --> B{Identity supplied?}
    B -- Yes --> C{Identity valid?}
    C -- Yes --> H([Continue to access checks])
    C -- No --> G([Refuse the request])
    B -- No --> D[Show sign-in page]
    D --> E{Which sign-in method?}
    E -- Microsoft --> F[Sign in with Microsoft Entra ID]
    E -- Admin, when enabled --> J[Submit the portal password form]
    F --> K{Sign-in successful?}
    J --> K
    K -- Yes --> C
    K -- No --> L([Sign-in unsuccessful])
```

**Microsoft sign-in.** The Cloudflare proxy forwards requests to Azure App Service. App Service handles the Microsoft Entra ID exchange and supplies a trusted identity header. TrendCraft validates the header and identifies the account by its tenant ID and object ID. A missing identity on a protected route requires sign-in. A malformed identity is refused.

**Admin sign in.** The link opens `/owner/sign-in` beneath **Continue with Microsoft** when the password configuration is valid. App Service must also allow requests to reach the form (`infra/sign-in.sh --owner-access`). TrendCraft verifies passwords with scrypt, limits failed attempts and issues a signed, three-hour session cookie. Both sign-in methods enter the same access checks. Staff permissions come from the user record.

**Public and protected routes.** `/healthz`, `/privacy` and `/faq` are public. With platform-enforced sign-in, App Service redirects signed-out browser requests for protected routes to Microsoft. When password access is enabled, TrendCraft handles the protected-route check and returns HTTP 401 for missing identity.

**The account photo.** The server uses the sign-in session's delegated `User.Read` permission to ask for the caller's own 96x96 photo. `/me/photo` returns a checked JPEG or PNG of at most 256 KB. A photo with a mismatched declared length or a missing end marker returns an empty 404 and the initial stays visible. The page adds an opaque tag derived from the session credential so the browser can tell the cached images apart after an account switch. Only the current session's tagged address allows private caching for an hour, with `Vary: Cookie`. The access token and directory identifiers stay out of the photo address. A page restored with Back checks its photo address against a fresh page before showing it.

**Locally** there is no Microsoft sign-in. The **local identity shim** provides invented identities, switched at `/local/switch/<name>`, and `PORTAL_LOCAL_PHOTOS` stands in for their photos. Both work only when `ENV` is exactly `local`, and the app refuses to start with either on Azure (`app/identity.py`, `refuse_to_start_if_shim_is_unsafe`).

## 2. What a person may see

After sign-in, the app checks tenant eligibility and the permissions for the requested page. Customer requests select one customer for the **transaction**, and database row-level security filters customer rows.

```mermaid
flowchart TD
    A([Authenticated request]) --> B{Allowed tenant?}
    B -- No --> C([Refused and audited])
    B -- Yes --> D{Page type?}
    D -- Customer --> E{Assigned to a customer?}
    E -- No --> F([Not yet assigned and audited])
    E -- Yes --> G[Select one customer for the transaction]
    G --> H([Return rows permitted by row-level security])
    D -- Staff --> I{Staff flag?}
    I -- No --> J([Not found and audited])
    I -- Yes --> K([Open staff page with staff database role])
```

**Allowed organisations.** `PORTAL_ALLOWED_TENANTS` lists the organisations whose people may use the portal at all; empty means nobody. Anyone else gets the refusal page (403) and an audit row (`app/web/gate.py`, `signed_in_caller`). The list is an app setting set from a shell, never logged.

**Memberships.** Staff open a user in Admin to manage customer memberships and account status. Users without a membership see the "not yet assigned" page on customer routes. Disabled accounts are refused access to protected pages. Staff routes also check the staff flag.

**One customer at a time.** A person with several customers, such as an adviser who works for two firms, still sees one at a time. Which one is stored on their own row in the database, never in a cookie, header or form, and a foreign key lets it name only one of their own memberships. They switch with the organisation switcher in the rail (in the account menu on a phone); the server stores the new choice only if it is one of their memberships and writes an audit row either way. A page only ever shows one customer: a live update drawn for another customer, after a switch in another tab, reloads the whole page instead of mixing the two.

**The database does the filtering.** Every customer table has **row-level security**: the database attaches a **policy** to the table that lets the app's login see or change a row only when the row belongs to the customer set for this transaction. So when the portal asks for "all orders", the database returns "this customer's orders", and a query that forgot to filter would still be filtered. The setting lasts only for the transaction, so it cannot leak to the next request on a reused connection. [`database.md`](database.md) explains the roles, the one shared policy expression and the request step by step.

### Why another customer's record looks exactly like a missing one

Order, course, person and programme links use the records' stored IDs. The database hides another customer's record, so requesting it produces the same "not found" page, byte for byte, as requesting a missing record (`app/web/errors.py`, `show_not_found`).

A failed order lookup writes a "detail not found" audit row with the address pattern and the ID as typed (up to 200 characters). Later, the staff audit page looks each such row up with full access and labels it "another customer's record", "unknown ID" or "own record" (`app/db.py`, `classify_not_found`). That is how staff can see someone probing for other customers' data without the customer-facing page ever telling the prober anything.

**Contractors.** Staff can mark a person a **contractor**, an outside person given access to chosen customers. It is a label only: it grants nothing, appears in no policy, and a contractor sees exactly their memberships, as anyone else does. The line under their name reads "Contractor".

**Staff.** Staff are people whose user row has the **staff flag**, set only by a command (`python -m app.cli grant-staff`), never through the website. For one transaction at a time, staff pages switch to a database role that may read every customer (`app/db.py`, `switch_to_ops_role`). Anyone else who opens a staff address gets the same "not found" page as for a missing record, and the attempt is audited. Staff forms sent from another website are refused.

**The audit log** records refusals, unassigned visits, failed lookups, staff changes, switches and syncs, without names, email or internet addresses. Staff see the newest rows in Operations. See [The audit log](database.md#the-audit-log) for the event list.

## 3. Where the data comes from

The demonstration uses two snapshots of fictional CRM and learning-platform data. Each snapshot comprises one file per source.

```mermaid
flowchart TD
    A([App starts, timer fires, or staff select Sync now]) --> B{Reconcile lock available?}
    B -- No --> C([Already running])
    B -- Yes --> D[Read the selected upstream snapshot]
    D --> E[Reconcile customer tables]
    E --> F[Record sync time and changes]
    F --> G([Sync complete])
```

- **The demo data.** `demo_data/crm_snapshot_1.json` and `demo_data/learning_snapshot_1.json` hold three invented firms (two active, one dormant), their account managers, contacts, products, orders, learners, programmes and enrolments. Snapshot 2 differs in three ways: a new order appears, one order changes status, and one learner's completion changes. Every record has a fixed ID, so a saved link still works after a reset.
- **The reconcile** (`app/sync.py`, `reconcile`) reads one snapshot and makes the customer tables match it. It adds missing rows and updates changed ones parents first, and removes rows that are gone children first, so nothing ever points at a missing row. It records how many rows changed in each table, a short list of the changes, and the time. It runs as `portal_ops`, because it writes every customer's rows.
- **The sync time.** A one-row table called `sync_status` remembers which snapshot the "upstream" systems hold, which one was last applied, and when. Customers see only when the portal last synced and how long ago (in My account, and on Point of contact when it is opened about a learner's completion), and a plain "Records may be out of date" line at the top of the worksheet when the last sync is more than two hours old. The counts and the list of changes name records from every customer, so the app's login is not allowed to read those columns at all; only the staff page shows them.
- **Stage next update** (a staff button) tells the portal the upstream systems now hold snapshot 2. Customers see no change yet; the staff page says upstream has changes not yet applied, and an audit row is written.
- **Sync now** (a staff button) runs the reconcile at once: the changed order and the sync time both move.
- **The timer.** The app also runs the reconcile once when it starts and then every 30 minutes, in the background.
- **One at a time.** Every reconcile first takes a database **advisory lock**: a named lock that only one transaction can hold. If the timer or the button starts a reconcile while one is running, it reports "already running" and does nothing; the reset command waits its turn instead. That keeps the timer and the button from tripping over each other, even with several copies of the app.
- **Reset.** The command `python -m app.cli reset` puts snapshot 1 back and prints how long it took (the test allows up to 30 seconds; on a local database it is far quicker). Users, memberships and the audit log are left alone, so the demo users still see their customers afterwards.

No customer page changes customer data. Each customer request records the person's last-seen time, and some add an audit row.

**People names and portraits.** A user imports display names and portraits from Microsoft Entra ID with `tools/directory_profiles.py`. The portal reads the imported profiles from PostgreSQL and serves portraits within the customer scope. Before import, People shows names from the demo snapshot. See [Directory names and portraits](database.md#directory-names-and-portraits).

## 4. How a release reaches production

There is one environment on Azure, production, at https://trendcraft.hu. There is no pipeline: a push to `main` starts nothing. The checks and release are run manually.

```mermaid
flowchart TD
    A([Checked commit on clean main]) --> B[Pin commit and export its files]
    B --> C{Migration and database checks pass?}
    C -- No --> E([Stop before upload])
    C -- Yes --> D{Sign-in required on protected routes?}
    D -- No --> E
    D -- Yes --> F[Build and upload the release zip]
    F --> G{Upload successful?}
    G -- No --> H([Deployment failed])
    G -- Yes --> J{Post-deployment checks pass?}
    J -- No --> H
    J -- Yes --> I([Deployment verified])
```

1. **Check.** Run `./check.sh` on the commit. It creates a fresh database, runs the build check and test suites, and dry-runs the infrastructure scripts. A real deployment requires a clean `main` checkout and `--checked-commit` with the full SHA; the argument records that the checks passed, but the script does not run them.
2. **Database.** The script exports the pinned commit, opens a temporary database firewall rule, applies forward migrations as `portal_owner` and runs the build check. It removes the rule before checking sign-in and uploading the package. Exit cleanup retries removal if the database step ends early. The owner connection string comes from Key Vault and is available only to the deployment commands that need it.
3. **Upload.** The script confirms that sign-in is enforced, builds a zip from the exported commit with its Python packages, and uploads it into a cleaned web root. It also checks that server-side builds are disabled.
4. **Release checks.** `/healthz` must report the new commit, status `ok` and a numeric sync age. An unauthenticated request to `/orders` must require sign-in. A failed check fails the release command.

For an incompatible schema change, `--stop-app` checks sign-in before stopping the app, then migrates and uploads while it is stopped. If the schema or uploaded code may have changed and a later step fails, the app remains stopped for recovery. `--recover-stopped` handles a retry.

[`infra/README.md`](../infra/README.md#releasing) has the commands, schema changes that need the app stopped, recovery and rollback.

## 5. The health check

`/healthz` is open without sign-in. It answers "ok" (status 200) with the seconds since the last sync and the running commit, but only when the database provides a connection within 3 seconds, answers within a further 3 seconds, and the last sync is less than 2 hours old. Otherwise it answers "degraded" (status 503) and nothing else (`app/web/routes/health.py`, `healthz`). It detects database connection failures and overdue syncs. During password setup it can also confirm the running app loaded the intended settings by returning a per-run revision. The release script checks it after upload.

The app sends no telemetry from inside itself. Errors go to the server log with the error type and the request path, never the error's message.

## Glossary

**Allow-list.** The organisations whose people may use the portal at all; anything not on it is refused.

**App Service authentication.** The Azure web hosting feature that handles Microsoft sign-in and passes identity claims to the portal.

**Audit log.** The table recording refusals, unassigned visits, failed lookups, staff changes, switches and syncs. The app and staff roles can add rows but not change or delete them.

**Build check.** `checks/build_check.py`: inspects the database schema and permissions and fails, naming the object, if a safety rule is broken.

**Advisory lock.** A named database lock that only one transaction can hold, so two copies of the same job never run together.

**Canary.** A test value used to detect whether one customer's data appears in another customer's response.

**Claim.** One fact about the signed-in person that Microsoft vouches for, such as their tenant ID.

**Connection pool.** Database connections kept open for reuse by requests.

**Contractor.** A label for an outside person given access to chosen customers. It grants nothing.

**CRM.** Customer relationship management system, the source of sales and account records.

**Customer.** One of the invented client firms. Every customer table row belongs to exactly one customer.

**Demo data.** A file of invented data used in place of a real system.

**Header.** A labelled line of information sent with a web request.

**Local identity shim.** A stand-in for Microsoft sign-in, used only locally, that provides invented identities.

**Membership.** One row saying a person may see one customer. A person may have several and works in one at a time.

**Migration.** A numbered SQL file that changes the database's structure, applied once, in order, never undone.

**Object ID.** The permanent ID of one account within its organisation's directory.

**Policy.** A rule attached to a table under row-level security, saying which rows a role may see or change.

**Reconcile.** Making the customer tables match a snapshot by adding, updating and removing rows.

**Role.** A database login or named set of permissions. The portal has three: `portal_owner`, `portal_app` and `portal_ops`.

**Row-level security.** A PostgreSQL feature that filters every query on a table through its policies.

**Snapshot.** One version of the invented upstream data. There are two.

**Staff flag.** A mark on a user row that allows the staff pages, set only by the `grant-staff` command.

**Tenant.** One organisation's directory in Microsoft Entra ID.

**Tenant ID.** The permanent ID of one organisation's directory.

**Transaction.** A group of database operations committed or rolled back together. Transaction-local settings expire when the transaction ends.
