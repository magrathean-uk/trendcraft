# How it works

A guided tour of the portal for someone who does not read code. Every technical word used here is explained in the glossary at the end; the first time an important one appears it is in bold. The file and function names in brackets are there so a reviewer can check a claim; you can skip them.

The portal is one website shared by several client firms. Each firm's people sign in with their own work account and see only their own firm's orders, products, people, reports and point of contact. The firms and everything about them are invented. The public "How it works" and "Privacy" pages are linked from My account.

Five parts:

1. [What happens when someone signs in](#1-what-happens-when-someone-signs-in)
2. [How the portal decides what they may see](#2-how-the-portal-decides-what-they-may-see)
3. [Where the data comes from](#3-where-the-data-comes-from)
4. [How a change reaches production](#4-how-a-change-reaches-production)
5. [How we know it is up](#5-how-we-know-it-is-up)

Then a [map of every file](#map-of-every-file) and the [glossary](#glossary).

---

## 1. What happens when someone signs in

Microsoft handles work-account passwords through **App Service authentication**. The portal receives identity claims from App Service.

```mermaid
sequenceDiagram
    participant B as Browser
    participant P as App Service sign-in
    participant E as Microsoft Entra ID
    participant A as Portal app
    B->>A: Opens the public landing page through App Service
    A->>B: Shows the sign-in choices
    B->>P: Chooses Microsoft sign-in
    P->>B: Redirects to Microsoft
    B->>E: Work account and password
    E->>B: Signed in, go back to the portal
    B->>P: Arrives with proof of sign-in
    P->>A: Passes the request on, with a sign-in header added
    A->>A: Reads tenant ID and object ID from the header
    A->>B: The page, or a refusal
```
*After Microsoft sign-in, App Service supplies identity claims. It can also provide the caller's Graph token for the profile photo.*

Step by step:

1. Someone opens the public landing page and chooses Microsoft sign-in. In the platform-enforced configuration, opening a protected page while signed out also redirects to Microsoft (`infra/authsettings.json`).
2. They sign in with their work account. The portal requests `openid`, `profile` and `email` for sign-in and delegated `User.Read` for the signed-in person's profile photo.
3. Microsoft sends them back. On requests in that Microsoft session, the platform adds an identity **header**. The header holds the person's **claims**: facts Microsoft vouches for.
4. The portal uses two claims for its access decisions: the **tenant ID** (which organisation's directory the account lives in) and the **object ID** (which account it is within that directory). Both are long random IDs that never change, even if the person's name or email changes. The first name is read too, for display in the account menu, and never decides anything (`app/identity.py`, `read_identity_from_header`).
5. The header is checked strictly before anything else happens. It must not be too large, must decode properly, and must hold one tenant ID and one object ID, each in the standard ID format (the same value sent twice is accepted). Two different values for the same claim, or an all-zero ID, are refused.
6. If a protected request reaches the portal without a valid session or an identity header, it returns a "sign-in problem" page (status **401**). If it is present but unreadable, the same page with status **403**. The reason is written to the server log, never shown on the page.

**Why the portal can trust the header.** Microsoft's App Service documentation ("Work with user identities in AuthN/AuthZ") says external requests are not allowed to set these headers, so they are present only if the platform set them. A visitor therefore cannot send their own header to pretend to be someone else. This is a property of the platform, not of our code.

**Optional owner sign-in.** When configured, the direct `/owner/sign-in` address is available to the owner. This portal form checks the separate owner password against a configured verifier and sets a signed session cookie. The Microsoft flow still works in this mode, with the portal checking access to protected pages.

**On a laptop** there is no Microsoft sign-in. A stand-in called the **local identity shim** plays invented users. The README's setup uses `/local/switch/client` and `/local/switch/staff` to change between them. It works only when the setting `ENV` is exactly `local`, and the app refuses to start at all if the shim is switched on while running on Azure (`app/identity.py`, `refuse_to_start_if_shim_is_unsafe`).

**The account photo.** The account slot shows the person's own Microsoft profile photo, else their initial. Sign-in asks Microsoft for one extra permission, `User.Read`, and App Service keeps the resulting Microsoft Graph token on the server, passing it to the portal in a header. `GET /me/photo` uses that token to ask Graph for the caller's own 96x96 photo at a fixed address and returns only a small, checked JPEG or PNG, never cached. The portal never sends that token to the browser, and a session can only ever get its own photo: the route takes no parameter, so the session decides whose photo it is. App Service's own `/.auth/me` endpoint can return the token to the same signed-in person; the portal uses its delegated `User.Read` access for the caller's photo. Any miss is an empty 404 and the initial stays (`app/photo.py`). Locally, `PORTAL_LOCAL_PHOTOS` names an image file per invented user instead, and the app refuses to start with it on Azure.

---

## 2. How the portal decides what they may see

Five checks, in order. The app checks the identity and the tenant list, reads the person's membership and sets the customer for the transaction; then the database itself, not the Python code, filters every row the page asks for.

```mermaid
flowchart TD
    A["1. Identity: tenant ID and object ID from the sign-in header"] --> B{"2. Tenant on the allow-list?"}
    B -- No --> R["Refusal page, 403, audit row"]
    B -- Yes --> C{"3. Membership row for this person?"}
    C -- No --> N["Not yet assigned page, audit row"]
    C -- Yes --> D["4. Database setting: this customer, for this transaction only"]
    D --> E["5. Row-level security: every customer table shows only that customer's rows"]
    E --> P["The page"]
```
*A customer request that fails any step stops there; only one that passes all five reaches a customer page. Staff pages need no membership: they check the staff flag instead (see Staff below).*

### Step 1: identity

Covered above. Only the tenant ID and object ID go any further. Names and email addresses from the sign-in are never stored.

### Step 2: the tenant allow-list

The setting `PORTAL_ALLOWED_TENANTS` lists the organisations whose people may use the portal at all. Empty means nobody. Someone from a tenant not on the list gets the refusal page (status 403), and an **audit** row records it (`app/main.py`, `signed_in_caller`). The list is set from the owner's own shell by the setup script as an app setting, never set by a deployment, and never logged; the repository holds only invented values for local runs.

### Step 3: membership

Being from an allowed organisation is not enough. A member of staff must also give the person access to at least one customer. Each grant is a row in the **membership** table, one per person and customer, and memberships are the only way a customer user reaches a customer's data (staff reach it through the staff role, below). Someone signed in but not yet assigned sees a "signed in, not yet assigned" page and nothing else, and that visit is audited too.

A person may hold several customers, for example an adviser who works for two client firms. They still see one at a time. The customer a person is working in is stored in the database, on their own user row (`app_users.chosen_customer_id`), and nowhere else: not in a cookie, header, query string or form. A foreign key pairs that column with the same person's own membership row, so the database itself refuses any customer the person has no membership for, whatever the browser sends, and clears the choice when staff remove that membership. People with two or more customers get an organisation switcher in the side rail, above their name (in the account menu on a phone). Choosing an organisation sends a form with that customer's ID; the server stores it if, and only if, it is one of the person's memberships, writes an audit row either way, and the next page shows the other customer. Staff tick, on the Admin page, which customers each person may see, so "access to X but not Y" is one row and one action.

Changing someone's access never overlaps their own page loads: the change locks the person's user row, which each of their requests also locks first, so a removal waits for a page already being built for that customer, and the next page sees the removal. The change and its audit rows commit together. In the browser, a page only ever shows one customer: a live update (People's search, Reports' "Check for updates") that comes back drawn for another customer, because the person switched in another tab, reloads the whole page instead of mixing the two, and a page brought back by the browser's Back button stays blank until a fresh request confirms it still belongs to the customer being worked in, otherwise it reloads. A switch never crossfades from one customer's page into the other's. The switcher works without JavaScript in the side rail; on a phone it lives in the account menu, which needs JavaScript.

### Step 4: the database setting

Every customer page request runs as one database **transaction**: a group of steps that either all happen or none do (`app/db.py`, `customer_request`). Inside it:

1. The portal tells the database who is asking: a setting called `app.user_key`, made of the tenant ID and object ID.
2. It records the visit: creates the person's user row the first time, otherwise updates "last seen".
3. It reads that person's own membership rows. The database lets it read only their own.
4. If there are any, it sets a second setting, `app.customer_id`, to one customer: the one stored as their choice, if it is still one of their memberships, otherwise the one they were given first.
5. The page's queries run.
6. The transaction ends, and both settings disappear with it.

Nothing the browser sends can choose the customer for a customer request. No customer web address carries a customer number. The only customer form that carries one is the organisation switcher's, and it does not choose the customer for any request: it asks the database to store a new choice, which the database refuses unless the person holds that membership. The staff page's forms carry one to say which customers a person may see.

Both settings are made with the "this transaction only" option. That matters because the portal keeps a small **connection pool**: a few database connections kept open and lent to one request after another. A setting that outlived its transaction could leak into the next person's request on the same connection. As a second safety net, the pool cleans every connection as it comes back, and throws it away if it cannot (`app/db.py`, `reset_connection_on_return`).

### Step 5: row-level security

Every customer table (customers, account managers, people, products, orders, order lines, programmes, enrolments) has a `customer_id` column and **row-level security** switched on. Row-level security means the database attaches a rule, called a **policy**, to the table, and silently filters every query through it. For the app's database login the rule is the same on every customer table:

> a row may be seen or written only when its `customer_id` equals the customer set for this transaction.

So when the portal asks for "all orders", the database returns "this customer's orders". The customer page queries in `app/data.py` never name a customer themselves. If someone wrote a query that forgot to filter, the database would still filter it.

Three details make this hold:

- **Forced.** Row-level security is "forced" on every table, so it applies even to the table's owner.
- **One shared rule.** The rule calls one small database function, `current_customer_id()`, so there is exactly one place to get it right. When no customer is set, the function returns "nothing", which matches no rows. It is written so that "no customer" means "no rows, no error" even on a connection that served another customer a moment ago (`migrations/0002_isolation.sql`, lines 5 to 12; `docs/database.md` explains the detail).
- **An ordinary login.** The app logs in to the database as `portal_app`, which owns nothing, is not a **superuser** and cannot skip row-level security. `docs/database.md` describes the three database **roles** in full.

### Why another customer's record looks exactly like a missing one

Order, course, person and programme links use the records' stored IDs. The database hides another customer's record, so requesting it produces the same "not found" page, byte for byte, as requesting a missing record (`app/main.py`, `show_not_found`).

A failed order lookup writes a "detail not found" audit row with the address pattern and the ID as typed (up to 200 characters). Later, the staff audit page looks each such row up with full access and labels it "another customer's record", "unknown ID" or "own record" (`app/db.py`, `classify_not_found`). That is how staff can see someone probing for other customers' data without the customer-facing page ever telling the prober anything.

### Staff

A person may also be marked a **contractor**: an outside person staff have given access to chosen customers. It is a label for access management and grants nothing by itself. It lives on the person's own user row (`app_users.kind`, `member` or `contractor`, nothing else), appears in no policy, and only staff can set or clear it, with the Contractor tick box on the Admin page or `python -m app.cli mark-contractor`; the app's own login can read the person's own mark but never change it. A contractor sees exactly the customers they hold memberships of, as anyone else does. The portal shows the word "Contractor" on the line under their name in the account menu and on My account, and staff see it beside that person on the Admin page, so "a contractor with access to X but not Y" reads at a glance.

Staff are people whose user row has the **staff flag**, set only by an operator command (`python -m app.cli grant-staff`), never through the website. Staff pages need to see every customer, so after the sign-in checks, for the length of one transaction the app switches to a third role, `portal_ops`, which has its own policy allowing all rows (`app/db.py`, `switch_to_ops_role`). The switch ends with the transaction. Anyone without the staff flag who opens a staff address gets the same "not found" page as for a missing record, as if the page did not exist, and the attempt is audited. Staff forms are also refused, and audited, if they were sent from another website.

### What the audit log records

Eight kinds of event: refused tenant, unassigned visit, detail not found, staff assign (each grant and each removal, one row per customer), simulate change, sync, switch customer (a switch, or a refused one) and contractor mark (staff or the operator command set or clear the mark). Each row holds the time, the event, the outcome, the tenant ID, object ID, customer, the address pattern and the ID asked for (as typed, up to 200 characters). Nothing else is taken from the sign-in: no names, email addresses or internet addresses. An unreadable sign-in header goes to the server log, not the audit log, and the staff page shows the newest 12 rows. The app's login can add audit rows but never read them; only staff, through `portal_ops`, can read them, and screens show every ID whole. Staff membership and contractor changes commit together with their audit rows (`app/db.py`, `insert_audit`). Refusals use a separate short transaction so their audit rows survive a failed request (`write_audit`).

---

## 3. Where the data comes from

A real portal would copy data from a firm's sales system (a **CRM**) and its learning platform. Here those two systems are stood in for by four files of invented data, called **fixtures**, in two versions called **snapshots**.

```mermaid
flowchart LR
    F1["Fixture files, snapshot 1"] --> R["Reconcile"]
    F2["Fixture files, snapshot 2"] --> R
    S["Staff: simulate upstream change"] -- "upstream is now snapshot 2" --> U["Sync status table"]
    U -- "which snapshot to apply" --> R
    T["Timer, every 30 minutes"] --> R
    N["Staff: sync now"] --> R
    R -- "insert, update, delete rows" --> C["Customer tables"]
    R -- "time, counts, list of changes" --> U
```
*The reconcile makes the customer tables match whichever snapshot is current, and moves the "last synced" time.*

- **The fixtures.** `fixtures/crm-snapshot-1.json` and `fixtures/learning-snapshot-1.json` hold three invented firms (two active, one dormant), their account managers, contacts, products, orders, learners, programmes and enrolments. Snapshot 2 differs in three ways: a new order appears, one order changes status, and one learner's completion changes. Every record has a fixed ID, so a saved link still works after a reset.
- **The reconcile** (`app/sync.py`, `reconcile`) reads one snapshot and makes the customer tables match it. It adds missing rows and updates changed ones parents first, and removes rows that are gone children first, so nothing ever points at a missing row. It records how many rows changed in each table, a short list of the changes, and the time. It runs as `portal_ops`, because it writes every customer's rows.
- **The sync time.** A one-row table called `sync_status` remembers which snapshot the "upstream" systems hold, which one was last applied, and when. Customers see only when the portal last synced and how long ago (in the foot of course, programme, learner and contact pages), and a plain "Sync overdue" line at the top of the page when the last sync is more than two hours old. The counts and the list of changes name records from every customer, so the app's login is not allowed to read those columns at all; only the staff page shows them.
- **Stage next update** (a staff button) tells the portal the upstream systems now hold snapshot 2. Customers see no change yet; the staff page says upstream has changes not yet applied, and an audit row is written.
- **Sync now** (a staff button) runs the reconcile at once: the changed order and the sync time both move.
- **The timer.** The app also runs the reconcile once when it starts and then every 30 minutes, in the background.
- **One at a time.** Every reconcile first takes a database **advisory lock**: a named lock that only one transaction can hold. If the timer or the button starts a reconcile while one is running, it reports "already running" and does nothing; the reset command waits its turn instead. That keeps the timer and the button from tripping over each other, even with several copies of the app.
- **Reset.** The operator command `python -m app.cli reset` puts snapshot 1 back and prints how long it took (the test allows up to 30 seconds; on a local database it is far quicker). Users, memberships and the audit log are left alone, so the demo users still see their customers afterwards.

No customer page changes customer data. Each customer request records the person's last-seen time, and some add an audit row.

---

## 4. How a change reaches production

There are two environments on Azure: `test` and `prod`. Both hold the same invented data; "prod" is simply the second stage, deployed only once test is healthy on the same commit. (An installation with no test site deploys prod alone with `--checked-commit <full SHA>`: the owner states that the full `./check.sh` passed on that exact commit, and that replaces the test gate; every other step is the same. The same flag goes on `--stop-app` and `--recover-stopped` runs, with the full SHA of each release or revert commit.) There is no automated pipeline: a push to `main` starts nothing. The owner runs the checks and the deployments by hand from their Mac.

```mermaid
flowchart TD
    C["./check.sh: every check and test suite on a fresh local PostgreSQL, plus dry runs of the infra scripts"] --> M["Commit on main"]
    M --> T["infra/deploy.sh test: migrate, build check, sign-in check, upload, smoke test"]
    T -- "test reports this commit" --> P["infra/deploy.sh prod: the same steps"]
```
*Prod gets only a commit that is already running and healthy on test.*

1. **Check.** `./check.sh` builds a fresh database and runs the **build check** and every test suite on it. It also checks the infrastructure scripts for mistakes and runs each script that changes Azure or Entra in "dry run" mode, which prints what it would do; it fails if a dry run calls `az`, `gh` or `curl`. It is the only gate, and nothing enforces running it: it is run before every commit and every deployment.
2. **Commit.** The change is committed on `main`. Committing or pushing deploys nothing.
3. **Test.** `infra/deploy.sh test` updates `test`: first the database, then the app. It refuses a checkout with uncommitted changes or any branch but `main`, so what it uploads is exactly the commit it reports.
4. **Prod.** `infra/deploy.sh prod` runs the same steps, and refuses to start unless test passes the same smoke check on the same commit: healthy, the right version, and `/orders` requiring sign-in. Without a test site, `infra/deploy.sh --checked-commit <full SHA> prod` takes the place of that gate and the test site is never queried; the schema-change stop, recovery and rollback commands (`infra/README.md`) take the same flag, with the full SHA of the release or revert commit that passed `./check.sh`.

**Database first.** Schema changes live in numbered SQL files in `migrations/`. The **migration** step applies any file not yet applied, in order, forward only, as the `portal_owner` login. The owner's connection string is kept in Key Vault; the deployment script reads it on the owner's Mac at run time, never prints it, and hands it only to the migration and build-check commands; the running app never has it. Azure's database firewall is closed by default, so the script opens one rule for the Mac's address, migrates, runs the build check on the migrated database, and removes the rule again however the script ends, even if a step failed; the deployment lock is held until that removal finishes.

**Deploy and smoke test.** Before uploading, the script checks for a Microsoft sign-in redirect or a verified owner-mode 401 on `/orders`. It then uploads a zip of the commit's files, taken from git at the start so later commits cannot slip in, with the Python packages built on the Mac (`infra/build-zip.sh`), so Azure installs nothing, and a small file, `build-commit.txt`, naming the commit. The upload first empties the site's folder, so it holds exactly the zip and nothing left from an earlier version, and the script checks that Azure will not build a copy of its own. Then a **smoke test**: the health check must answer "ok" with the right version (the short **commit** ID), which the running code reads from its own `build-commit.txt`, so only the new code can give it, and `/orders` must still require sign-in. If either fails, the script stops and says why. One deployment runs at a time.

---

## 5. How we know it is up

```mermaid
flowchart LR
    AT["Availability tests: 5 locations, every 15 minutes"] --> H["/healthz on test and on prod"]
    H -- "not ok" --> AR["Alert rule"]
    AR --> AZ["Fired alert in Azure, resolved on recovery"]
    AR --> AG["Action group: notifications not delivered in this demo"]
    BU["Budget: 15 pounds a month"] -- "thresholds at 50, 80 and 100 percent" --> AG
```
*Microsoft checks the portal from five places every quarter of an hour; a failure shows as a fired alert in Azure.*

- **The health check.** `/healthz` is open without sign-in. It answers "ok" (status 200) with how many seconds ago the last sync ran and the version (the commit the running code was built from), but only when the database hands over a connection within 3 seconds and answers its query within a further 3 seconds, and the last sync is less than 2 hours old. Otherwise it answers "degraded" (status 503) and nothing else (`app/main.py`, `healthz`). So it catches both "the database is down" and "the sync has stopped".
- **Availability tests.** Azure Application Insights calls `/healthz` on each app every 15 minutes from five locations (UK South, UK West, North Europe, West Europe, France Central). A test passes only on status 200 with `"status":"ok"` in the body; it does not follow redirects, and it retries before calling a failure.
- **Alert.** An **alert rule** checks the test results every minute over the last five minutes and fires when a test fails from one or more locations. It fires within about five minutes of an outage, resolves when the health check passes again, and shows in the Azure portal; this was rehearsed twice on test on 26 November 2026. Its **action group** holds one email address, but notification delivery is not set up in this demo: Microsoft does not deliver its service mail to a domain registered in an unlicensed tenant. Production would route the action group to the on-call channel.
- **Budget.** A monthly budget of £15, in the subscription's billing currency and covering the whole subscription, has thresholds at 50, 80 and 100 percent of actual spending. Its notifications go to the same undelivered address.
- **What is not collected.** The app sends no detailed telemetry from inside itself. Errors go to the server log with the error type and the request path, never the error's message.

The settings are made by `infra/monitoring.sh` and `infra/monitoring.json`.

---

## Map of every file

**Top level**

| File | What it is |
|---|---|
| `README.md` | What the portal is, how to run it, what it costs and what it does not do yet. |
| `CONTRIBUTING.md` | Four house rules for anyone changing the code. |
| `check.sh` | One command that builds a fresh local database and runs the build check, the design lint, the explain-it pointer check and every test suite (`--quick` skips the browser suite). |
| `requirements.txt` | Exact versions of the eight Python packages the app names; the packages they pull in are not pinned. |
| `requirements-dev.txt` | The extra packages only the tests need. |
| `.gitignore` | Files git should never pick up, such as the local Python environment and settings files. |

**The app (`app/`)**

| File | What it is |
|---|---|
| `app/main.py` | The front door: every web address, the sign-in gate in front of each page, the error pages and the 30-minute sync timer. |
| `app/identity.py` | Works out who is calling from the sign-in header (or the local shim) and holds the tenant allow-list. |
| `app/photo.py` | Fetches the caller's own profile photo from Microsoft Graph with their session's token (or the local stand-in) for `/me/photo`. |
| `app/db.py` | Every database conversation: the connection pool, the customer request transaction, the staff transaction and the audit writer. |
| `app/data.py` | The read-only queries behind each page. |
| `app/sync.py` | Copies the fixture snapshots into the customer tables and records what changed. |
| `app/cli.py` | The four operator commands: `bootstrap`, `migrate`, `reset` and `grant-staff`. |

**Interface (`app/templates/` and `app/static/`)**: every page, drawn in the look and motion carried over from the author's own iOS app. `app/main.py` passes templates the formatted values they display.

| File | What it is |
|---|---|
| `app/templates/base.html` | The shell every page shares: device appearance, sidebar, phone tab bar and account menu. The menu links to My account, Sign out and Admin for staff. |
| `app/templates/_parts.html` | Small shared pieces: a line of facts joined by dots, the system-page layout, the back link. |
| `app/templates/_icons.html` | The interface icons as one inline drawing set (Material Symbols Rounded, Apache 2.0). |
| `app/templates/overview.html` | The customer's home page with running programmes, recent orders and a point of contact. |
| `app/templates/orders.html` | The customer's orders in open and closed groups, each linked to its receipt. |
| `app/templates/order_detail.html` | One order receipt with links from its lines to their courses. |
| `app/templates/products.html`, `product_detail.html` | The course catalogue and each course's orders and programmes. |
| `app/templates/people.html`, `person_detail.html` | The searchable contacts and learners directory, with profiles and learner enrolments. |
| `app/templates/reports.html`, `programme_detail.html` | Programme reports and charts, with links to each programme's course and learner roster. |
| `app/templates/contact.html` | The point of contact, opened from the Overview card. |
| `app/templates/me.html` | My account shows the person's role and customer, links to help and privacy, and shows their tenant and object IDs under Support details. |
| `app/templates/admin.html` | The staff page: upstream sync and its two actions, pending users, users with access and the live audit log. |
| `app/templates/not_assigned.html` | "Signed in, not yet assigned." |
| `app/templates/refused.html` | The refusal page for an organisation not on the allow-list. |
| `app/templates/not_found.html` | The one "not found" page, the same for every reason. |
| `app/templates/sign_in_problem.html` | Shown when the sign-in header is missing or unreadable. |
| `app/templates/cross_site.html` | Shown when a staff form arrives from another website. |
| `app/templates/error.html` | Shown after an unexpected failure, with no detail. |
| `app/templates/signed_out.html` | Shown after signing out. |
| `app/templates/privacy.html` | What the portal keeps and the date everything is deleted. |
| `app/templates/how_it_works.html` | The public "How it works" page: the five steps from signing in to your own rows. |
| `app/static/tokens.css` | The only file allowed raw colours, sizes, speeds and curves; everything else uses these names. |
| `app/static/app.css` | Layout and components, built only from token names. |
| `app/static/motion.css` | Every animation, on three speeds (200, 300 and 350 ms) plus 600 ms for charts and the How It Works steps, with reduced motion as a short fade. |
| `app/static/app.js` | Small behaviours: numbers rolling to their value, the account menu, the charts, the How It Works steps and the live staff page. |
| `app/static/transitions.js` | Coordinates the shared page crossfade and restores focus to the selected record on return. |
| `app/static/favicon.svg`, `favicon.png`, `apple-touch-icon.png` | The portal's icon. |
| `app/static/icons-licence.txt` | The icon set's licence notice. |
| `docs/design.md` | The design system in words: tokens, motion and the rules the lint enforces. |

**Database (`migrations/`)**

| File | What it is |
|---|---|
| `migrations/0001_tables.sql` | Creates every table, with keys that tie each child row to its own customer. |
| `migrations/0002_isolation.sql` | Switches on row-level security everywhere and writes the policies and permissions that keep customers apart. |
| `migrations/0003_several_memberships.sql` | Lets a person hold several customers and stores which one they are working in, tied by the database to their own memberships. |

**Invented data (`fixtures/`)**

| File | What it is |
|---|---|
| `fixtures/crm-snapshot-1.json` | The pretend sales system: firms, account managers, contacts, products and orders. |
| `fixtures/crm-snapshot-2.json` | The same with one new order and one changed order status. |
| `fixtures/learning-snapshot-1.json` | The pretend learning platform: learners, programmes and enrolments. |
| `fixtures/learning-snapshot-2.json` | The same with one learner's completion changed. |

**Checks and tests**

| File | What it is |
|---|---|
| `checks/build_check.py` | Reads the database's own catalogue and fails, naming the object, if any of the isolation safeguards it checks is missing. |
| `tests/conftest.py` | Gives every test run its own throwaway database, loaded with snapshot 1, and fresh passwords for the `portal_app` and `portal_owner` roles (roles are shared by the whole local server, so a local demo's passwords change too). |
| `tests/test_db_isolation.py` | Shows, for every customer table found in the catalogue, that customer A can neither read nor change customer B's rows, with checks that the test is not vacuous. |
| `tests/test_build_check.py` | Breaks the database on purpose in 64 ways and proves the build check catches each one. |
| `tests/test_routes.py` | Visits every web address the app has and proves each is either public or keeps customers apart. |
| `tests/test_request_flow.py` | Proves the whole request path: refusal, not yet assigned, audit after "not found", staff actions, sync and health. |
| `tests/test_memberships.py` | Proves, in the database, that a person with two customers sees one at a time, can choose only their own, cannot change memberships, and that the upgrade keeps every membership. |
| `tests/test_access_races.py` | Proves, with two real database connections in a fixed order, that a staff change to someone's access waits for their running request (and the other way round), that two Admin saves never merge, and that each access change commits with its audit row. |
| `tests/test_switcher.py` | Proves the organisation switch and per-customer staff access through HTTP, including refusals, audit rows and forged browser values. |
| `tests/test_audit.py` | Proves audit rows survive a failed request and that the app can write them but never read them. |
| `tests/test_sync.py` | Proves the reconcile applies exactly the snapshot 2 changes, runs one at a time, and that reset finishes within 30 seconds and keeps users. |
| `tests/test_photo.py` | Proves `/me/photo` with a stand-in Graph: the fixed address, the safe headers, every miss as an empty 404, no token in a reply or log, and the local stand-in refused on Azure. |
| `tests/test_identity.py` | Tests that the sign-in header reader, the allow-list and the local shim refuse the bad inputs it lists, using an invented header and the redacted real one. |
| `checks/explain_it_pointers.py` | Fails the build if a line range in `docs/explain-it.md` is past the end of its file or no longer contains the function or text it names. |
| `checks/design_lint.py` | Fails the build if any stylesheet or template outside `tokens.css` uses a raw colour, size, speed or other banned value. |
| `tests/test_design_browser.py` | Starts the real app and opens every page in Chromium, WebKit and Firefox at three widths in both themes, checking for sideways scroll, errors, layout shift, dead controls and motion rules. |
| `tests/fixtures/principal_synthetic.json` | An invented sign-in header in the platform's format, for the identity tests. |
| `tests/fixtures/principal_captured.json` | A real sign-in header captured in the sign-in trial, with every ID, name and email swapped for invented ones. |

**Infrastructure (`infra/`)**

| File | What it is |
|---|---|
| `infra/README.md` | The order to run the scripts in, what each one creates, and what it costs. |
| `infra/lib.sh` | Shared helpers for the scripts: dry-run mode and hiding of IDs in any error text. |
| `infra/app-registration.sh` | Creates the Microsoft sign-in registration with the sign-in scopes and delegated `User.Read`. |
| `infra/authsettings.json` | The sign-in settings for the platform, including the pages left open without sign-in. |
| `infra/environments.sh` | Builds test and prod: app plan, two web apps, two databases, firewall rules and the Key Vault. |
| `infra/azure_bootstrap.py` | Creates the three database roles and the database on Azure, whose admin is not a superuser. |
| `infra/sign-in.sh` | Switches on Microsoft sign-in for the test and prod apps. |
| `infra/monitoring.sh` | Sets up the availability tests, the alert rules and their action group, and the £15 budget. |
| `infra/monitoring.json` | The Azure template `monitoring.sh` deploys for the tests and alerts. |
| `infra/database-command.sh` | Runs `migrate`, `reset` or `grant-staff` against test or prod from the owner's machine. |
| `infra/deploy.sh` | Deploys the committed `main` to test or prod from the owner's Mac: migrate and build check, sign-in check, clean upload, smoke test that the running code is this commit. Prod only after test reports the same commit. |
| `infra/build-zip.sh` | Builds the zip `deploy.sh` uploads: the committed files, the Python packages built for Linux, and `build-commit.txt` naming the commit. |
| `infra/redact_principal.py` | Turns a real sign-in header into a test fixture: swaps IDs, names, emails and other values for invented ones, keeps claim types, dates and the sign-in method; read its output before committing. |
| `infra/demo-accounts-cleanup.sh` | Revokes the two demo accounts' sign-in sessions and deletes them; tokens already issued can work for up to an hour. |
| `infra/teardown.sh` | Deletes the Azure resources the scripts built, the Key Vault name, the custom role and the budget; the sign-in registrations stay until removed by hand. |

**Documents (`docs/`)**

| File | What it is |
|---|---|
| `docs/how-it-works.md` | This tour. |
| `docs/explain-it.md` | The ten questions a reviewer is most likely to ask, with short answers and where to look. |
| `docs/database.md` | How the database keeps customers apart, in more depth. |
| `docs/decisions.md` | One line per design decision, with the reason. |
| `docs/ai-mistakes.md` | The agent defects found and recorded during the build, and how each was caught. |

---

## Glossary

**200, 401, 403, 404, 500, 503.** Status numbers a website sends with each page. 200: all is well. 401: you have not signed in. 403: signed in, but not allowed. 404: not found. 500: something broke on the server. 503: the service is not healthy right now.

**Action group.** An Azure list of who to tell when an alert fires; here, one email address, whose mail is not delivered in this demo.

**Advisory lock.** A named lock in PostgreSQL that the application chooses to take. Only one transaction can hold it at a time, so it stops two copies of the same job running together.

**Alert rule.** An Azure rule that watches a measurement, here the availability test results, and fires when it goes wrong.

**Allow-list.** A list of what is permitted; anything not on it is refused. Here, the organisations whose people may use the portal.

**App Service.** Microsoft Azure's service for running websites. The portal runs on it.

**App Service authentication.** A feature of App Service that handles Microsoft sign-in and passes identity claims to the portal.

**App Service plan.** The machine, rented by the hour, that App Service runs the web apps on. Here one small plan (size B1) runs both test and prod.

**Application Insights.** Azure's monitoring service. Here it is used only for the availability tests.

**Audit log.** The table that records refused organisations, unassigned visits, "not found" order requests, staff actions (including refused staff-page visits) and syncs. The app and staff roles can add rows but cannot change or delete them; the owner login used for migrations owns the table and is not restricted.

**Availability test.** A check that Azure runs on a schedule from several places in the world, calling a web address and recording whether the answer was right.

**Azure.** Microsoft's cloud, where the test and prod environments run.

**Backend.** One running PostgreSQL process serving one connection. Tests check the "same backend" to prove a connection really was reused.

**Base64.** A way of writing any data as plain letters and digits. The sign-in header is written this way.

**Branch.** A separate line of work in git. Changes are made on a branch and merged into `main`.

**Budget.** An Azure spending limit with thresholds that raise notifications as spending approaches it. It does not stop anything.

**Build check.** `checks/build_check.py`: a program that inspects the database's own description of itself and fails the build if a safety rule is broken, naming the table or object.

**BYPASSRLS.** A database permission that lets a login ignore row-level security. No portal login has it.

**Canary.** A unique made-up word planted in one customer's data by a test. If it ever appears on another customer's page, data has leaked.

**Catalogue.** The database's own tables describing every table, policy, role and permission. The build check and the tests read it.

**Claim.** One fact about the signed-in person that Microsoft vouches for, such as their tenant ID or object ID.

**CLI.** Command-line interface: commands typed in a terminal, such as `python -m app.cli reset`.

**Commit.** One saved change in git, with an ID. The short commit ID is the portal's version: the health check reports the one the running code was built from.

**Connection pool.** A few database connections kept open and lent to one request after another, which is faster than opening a new one each time.

**Connection string.** The address of a database together with the login name and password used to reach it.

**CRM.** Customer relationship management: a company's sales system, holding accounts, contacts and orders. Here it is pretend.

**Customer.** One of the invented client firms. Every customer table row belongs to exactly one customer.

**Customer table.** Any table whose rows belong to a customer and carry `customer_id`. All tables except four (users, membership, audit, sync status) and the migration record.

**Database function.** A small named piece of SQL stored in the database, such as `current_customer_id()`, which the policies call.

**Database setting.** A named value, such as `app.customer_id`, that the app sets inside a transaction for the policies to read.

**Dependencies.** The ready-made Python packages the app is built on, listed in `requirements.txt`, which pins the eight the app names but not the packages they pull in.

**Dry run.** Running a script so it prints what it would do without doing it. `./check.sh` fails if a dry run calls `az`, `gh` or `curl`.

**Environment.** One complete copy of the portal on Azure, here `test` and `prod`, each with its own web app, database and secrets.

**Environment setting.** A named value the app reads when it starts, such as `ENV` or `DATABASE_URL`. Settings keep configuration and secrets out of the code.

**Firewall rule.** An entry on the database's firewall allowing one internet address to connect. Apart from short-lived rules the deployment script and the operator's helper add and remove, everything else is shut out.

**Fixture.** A file of invented data used in place of a real system or a real sign-in.

**Forced row-level security.** Row-level security that applies even to the table's owner, which it otherwise would not.

**Foreign key.** A rule that a column must point at an existing row in another table. Here every link between customer tables includes `customer_id`, so a row can never point at another customer's row; a customer table's own link to `customers` is the plain `customer_id`.

**Git.** The tool that records every change to the files and who made it.

**Header.** A labelled line of information sent with a web request, alongside the page address.

**Health check.** The `/healthz` address, which reports whether the portal and its database are working.

**JSON.** A plain-text format for structured data, used by the fixture files and the health check.

**Key Vault.** Azure's locked store for secrets such as database passwords.

**Key Vault reference.** An app setting that, instead of holding a secret, points at a secret in Key Vault. The platform fetches it, so the secret never appears in the app's settings page.

**Local identity shim.** A stand-in for Microsoft sign-in, used only on a laptop, that plays invented users.

**Location.** One of Azure's data-centre regions, such as UK West. The portal runs in UK West only.

**Login.** A database role that can connect. The app's login is `portal_app`.

**Main.** The branch that holds the accepted version of the code. Pushing to it starts nothing; deployments are run by hand from it.

**Managed identity.** An identity Azure gives to a resource, such as a web app, so it can prove who it is without a stored password.

**Membership.** The table saying which customers each person may see, one row per person and customer. It is the only way a customer user reaches customer data; staff use the staff role instead. Which of them the person is working in is stored on their own user row and must be one of these rows.

**Merge.** Accepting a reviewed change into the `main` branch.

**Microsoft Entra ID.** Microsoft's service that holds an organisation's work accounts and signs them in. Formerly called Azure Active Directory.

**Migration.** A numbered SQL file that changes the database's structure. Each is applied once, in order, and never undone.

**Object ID.** The permanent ID of one account within its organisation's directory.

**Policy.** A rule attached to a table under row-level security, saying which rows a role may see or change.

**PostgreSQL.** The database the portal uses.

**Python.** The programming language the portal is written in.

**Reconcile.** Making the customer tables match a snapshot: adding, updating and removing rows as needed.

**Redirect.** A reply that sends the browser on to another address, such as the sign-in page.

**Repository.** The project's files and their full change history, kept on GitHub.

**Role.** A database login or a named set of permissions. The portal has three: `portal_owner`, `portal_app` and `portal_ops`.

**Roll back.** Undoing everything a transaction did, as if it never ran.

**Row-level security (RLS).** A PostgreSQL feature that filters every query on a table through a policy, so a login sees only the rows the policy allows.

**Schema.** The structure of the database: its tables, columns and rules.

**Secret.** A value that must not be shown, such as a password. The scripts never print one.

**Server log.** The text record the app writes while running, visible to operators, not to visitors.

**Smoke test.** A quick check straight after a deployment that the most basic things work.

**Snapshot.** One version of the invented upstream data. There are two.

**SQL.** The language used to talk to the database.

**Staff flag.** A yes/no mark on a user row that allows the staff pages. Set only by the `grant-staff` command.

**Stamp.** The "last updated" time shown to customers, moved by each sync.

**Superuser.** A database login that can do anything, including ignoring every policy. No portal login is one.

**Sync.** One run of the reconcile, from the timer or the "sync now" button.

**Telemetry.** Detailed measurements an app sends about itself while running. This portal sends none.

**Template.** A page layout with gaps that the app fills in with the data for each request.

**Tenant.** One organisation's directory in Microsoft Entra ID. A client firm's people usually sign in from their firm's tenant; the portal does not require it, because membership is per person.

**Tenant ID.** The permanent ID of one organisation's directory.

**Token.** A short-lived signed message that proves who someone is. Microsoft issues them at sign-in; the platform keeps them, not the app.

**Transaction.** A group of database steps that either all happen or none do. Settings made "for this transaction only" vanish when it ends.

**Upstream.** The systems the data comes from, here the pretend CRM and learning platform.
