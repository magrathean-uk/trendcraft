# How it works

A guided tour of the portal for someone who does not read code. Every technical word used here is explained in the glossary at the end; the first time an important one appears it is in bold. The file and function names in brackets are there so a reviewer can check a claim; you can skip them.

The portal is one website shared by several client firms. Each firm's people sign in with their own work account and see only their own firm's orders, products, people, reports and point of contact. The firms and everything about them are invented. The portal also has a "How it works" page of its own, open without signing in and linked from every page's footer, that tells the same story for a general audience.

Five parts:

1. [What happens when someone signs in](#1-what-happens-when-someone-signs-in)
2. [How the portal decides what they may see](#2-how-the-portal-decides-what-they-may-see)
3. [Where the data comes from](#3-where-the-data-comes-from)
4. [How a change reaches production](#4-how-a-change-reaches-production)
5. [How we know it is up](#5-how-we-know-it-is-up)

Then a [map of every file](#map-of-every-file) and the [glossary](#glossary).

---

## 1. What happens when someone signs in

The portal never sees a password. Signing in is done by Microsoft, in front of the portal, by a feature of the hosting service called **App Service authentication**.

```mermaid
sequenceDiagram
    participant B as Browser
    participant P as App Service sign-in
    participant E as Microsoft Entra ID
    participant A as Portal app
    B->>P: Opens a portal page
    P->>B: Not signed in, go to Microsoft
    B->>E: Work account and password
    E->>B: Signed in, go back to the portal
    B->>P: Arrives with proof of sign-in
    P->>A: Passes the request on, with a sign-in header added
    A->>A: Reads tenant ID and object ID from the header
    A->>B: The page, or a refusal
```
*The person signs in with Microsoft; the platform hands the portal only a short description of who they are.*

Step by step:

1. Someone opens any portal page. The platform sees they are not signed in and sends them to Microsoft's sign-in page. A few pages are left open to everyone: the health check, privacy, "How it works", "signed out", the site icon and the style files (`infra/authsettings.json`).
2. They sign in with their work account. The portal asks Microsoft for three things only: `openid`, `profile` and `email`, the minimum needed to know who someone is. It asks for no access to their mailbox, files or anything else.
3. Microsoft sends them back. From then on, the platform adds a **header** to every request it passes to the portal. The header holds the person's **claims**: facts Microsoft vouches for.
4. The portal reads two claims and trusts nothing else: the **tenant ID** (which organisation's directory the account lives in) and the **object ID** (which account it is within that directory). Both are long random IDs that never change, even if the person's name or email changes. The first name is read too, for the greeting only, and never decides anything (`app/identity.py`, `read_identity_from_header`).
5. The header is checked strictly before anything else happens. It must not be too large, must decode properly, and must hold exactly one tenant ID and one object ID, each in the standard ID format. Two different values for the same claim, or an all-zero ID, are refused.
6. If the header is missing, the person sees a "sign-in problem" page (status **401**). If it is present but unreadable, the same page with status **403**. The reason is written to the server log, never shown on the page.

**Why the portal can trust the header.** Microsoft's App Service documentation ("Work with user identities in AuthN/AuthZ") says external requests are not allowed to set these headers, so they are present only if the platform set them. A visitor therefore cannot send their own header to pretend to be someone else. This is a property of the platform, not of our code.

**On a laptop** there is no Microsoft sign-in. A stand-in called the **local identity shim** plays a list of invented users instead. It works only when the setting `ENV` is exactly `local`, and the app refuses to start at all if the shim is switched on while running on Azure (`app/identity.py`, `refuse_to_start_if_shim_is_unsafe`).

---

## 2. How the portal decides what they may see

Five checks, in order. The first two happen in the app. The last three happen inside the database, which is the point: the database itself, not the Python code, decides which rows a request may see.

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
*A request that fails any step stops there; only a request that passes all five reaches a page.*

### Step 1: identity

Covered above. Only the tenant ID and object ID go any further. Names and email addresses are never stored.

### Step 2: the tenant allow-list

The setting `PORTAL_ALLOWED_TENANTS` lists the organisations whose people may use the portal at all. Empty means nobody. Someone from a tenant not on the list gets the refusal page (status 403), and an **audit** row records it (`app/main.py`, `signed_in_caller`). The list is set by hand on the server, never written in the repository or in the pipeline, and never logged.

### Step 3: membership

Being from an allowed organisation is not enough. A member of staff must also assign the person to one customer. That assignment is a row in the **membership** table, and it is the only thing that grants access to a customer's data. Someone signed in but not yet assigned sees a "signed in, not yet assigned" page and nothing else, and that visit is audited too.

### Step 4: the database setting

Every page request runs as one database **transaction**: a group of steps that either all happen or none do (`app/db.py`, `customer_request`). Inside it:

1. The portal tells the database who is asking: a setting called `app.user_key`, made of the tenant ID and object ID.
2. It records the visit: creates the person's user row the first time, otherwise updates "last seen".
3. It reads that person's own membership row. The database lets it read only that one row.
4. If there is a membership, it sets a second setting, `app.customer_id`, to that customer.
5. The page's queries run.
6. The transaction ends, and both settings disappear with it.

Nothing the browser sends can choose the customer. There is no customer number in any web address or form that the database would believe.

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

If customer A's user types the address of one of customer B's orders, the database hides B's order. To the app, that order simply does not exist. So the person sees the same "not found" page, byte for byte, as for an order number that was never issued or a made-up one (`app/main.py`, `order_page` and `show_not_found`). The page gives away nothing, not even whether the record exists.

The portal still writes down that it happened: a "detail not found" audit row with the address pattern and the ID as typed. Later, the staff audit page looks each such row up with full access and labels it "another customer's record", "unknown ID" or "own record" (`app/db.py`, `classify_not_found`). That is how staff can see someone probing for other customers' data without the customer-facing page ever telling the prober anything.

### Staff

Staff are people whose user row has the **staff flag**, set only by an operator command (`python -m app.cli grant-staff`), never through the website. Staff pages need to see every customer, so for the length of one transaction the app switches to a third role, `portal_ops`, which has its own policy allowing all rows (`app/db.py`, `switch_to_ops_role`). The switch ends with the transaction. Anyone without the staff flag who opens a staff address gets the same "not found" page as for a missing record, as if the page did not exist. Staff forms are also refused if they were sent from another website.

### What the audit log records

Six kinds of event: refused tenant, unassigned visit, detail not found, staff assign (and remove), simulate change and sync. Each row holds the time, the event, the outcome, the tenant ID, object ID, customer, the address pattern and the ID asked for. No names, email addresses or internet addresses. The app's login can add audit rows but never read them; only staff, through `portal_ops`, can read them, and screens show the IDs shortened. Each audit row is written in its own short transaction after the request has finished, so a request that fails and is undone cannot take its own audit row with it (`app/db.py`, `write_audit`).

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
*The reconcile makes the customer tables match whichever snapshot is current, and moves the "last updated" stamp.*

- **The fixtures.** `fixtures/crm-snapshot-1.json` and `fixtures/learning-snapshot-1.json` hold three invented firms (two active, one dormant), their account managers, contacts, products, orders, learners, programmes and enrolments. Snapshot 2 differs in three ways: a new order appears, one order changes status, and one learner's completion changes. Every record has a fixed ID, so a saved link still works after a reset.
- **The reconcile** (`app/sync.py`, `reconcile`) reads one snapshot and makes the customer tables match it. It adds missing rows, updates changed ones and removes rows that are gone, parents before children so nothing ever points at a missing row. It records how many rows changed in each table, a short list of the changes, and the time. It runs as `portal_ops`, because it writes every customer's rows.
- **The stamp.** A one-row table called `sync_status` remembers which snapshot the "upstream" systems hold, which one was last applied, and when. Customers see only "last updated" and how long ago. The counts and the list of changes name records from every customer, so the app's login is not allowed to read those columns at all; only the staff page shows them.
- **Simulate upstream change** (a staff button) tells the portal the upstream systems now hold snapshot 2. Nothing visible changes yet.
- **Sync now** (a staff button) runs the reconcile at once: the changed order and the stamp both move.
- **The timer.** The app also runs the reconcile once when it starts and then every 30 minutes, in the background.
- **One at a time.** Every reconcile first takes a database **advisory lock**: a named lock that only one transaction can hold. If the timer or the button starts a reconcile while one is running, it reports "already running" and does nothing; the reset command waits its turn instead. That keeps the timer and the button from tripping over each other, even with several copies of the app.
- **Reset.** The operator command `python -m app.cli reset` puts snapshot 1 back, in well under a second. Users, memberships and the audit log are left alone, so the demo users still see their customers afterwards.

Customers cannot change any data. Every customer page only reads.

---

## 4. How a change reaches production

There are two environments on Azure: `test` and `prod`. Both hold the same invented data; "prod" is simply the second, approved stage. The pipeline runs on **GitHub Actions**.

```mermaid
flowchart TD
    PR["Pull request"] --> CI["CI: every check and test suite on a real PostgreSQL, plus dry runs of the infra scripts"]
    CI -- "all green, then merge" --> M["Merge to main"]
    M --> T2["Tests again, on the merged code"]
    T2 --> MT["Migrate the test database"]
    MT --> DT["Deploy to test, then smoke test"]
    DT --> A1{"Owner approves in GitHub"}
    A1 --> MP["Migrate the prod database"]
    MP --> A2{"Owner approves in GitHub"}
    A2 --> DP["Deploy to prod, then smoke test"]
```
*Nothing reaches prod without passing every test twice and two approvals by the owner.*

1. **Pull request.** Every proposed change runs `.github/workflows/ci.yml`. It starts a real PostgreSQL database on GitHub's machine and runs `./check.sh`: a fresh database, the **build check** and every test suite, exactly as on a laptop. A second job checks the infrastructure scripts for mistakes and runs each one in "dry run" mode, which prints what it would do and touches nothing.
2. **Merge.** Once the checks are green, the change is merged into the `main` branch.
3. **Test.** `.github/workflows/deploy.yml` runs the same tests again on the merged code, then updates `test`: first the database, then the app.
4. **Approval.** The `prod` **environment** in GitHub requires the repository owner's approval. GitHub asks once per job, so a prod release needs two approvals: one for the database step, one for the app.
5. **Prod.** The same two steps as for test.

**Database changes are a separate job.** Schema changes live in numbered SQL files in `migrations/`. The **migration** job applies any file not yet applied, in order, forward only, as the `portal_owner` login. The owner's password is held only as a secret of that GitHub environment; the running app never has it. Azure's database firewall is closed by default, so the job opens one rule for the address of the machine it is running on, migrates, and removes the rule again in a step that runs even if the migration failed.

**No stored Azure password.** GitHub proves who it is to Azure with **OIDC**: Azure trusts a specific GitHub environment, and each environment has its own **managed identity** that can deploy only to its own app and change only its own database firewall. The `test` job cannot touch prod.

**Deploy and smoke test.** The app job sets the version (the short **commit** ID) shown in the footer and in the health check, uploads the committed files, and lets Azure install the dependencies. Then a **smoke test**: the health check must answer "ok" with the right version, and the home page must send a visitor who has not signed in to the sign-in page. If either fails, the job fails.

---

## 5. How we know it is up

```mermaid
flowchart LR
    AT["Availability tests: 5 locations, every 15 minutes"] --> H["/healthz on test and on prod"]
    H -- "not ok" --> AR["Alert rule"]
    AR --> AG["Action group"]
    AG --> EM["Email to the owner"]
    BU["Budget: 15 pounds a month"] -- "50, 80 and 100 percent spent" --> EM
```
*Microsoft checks the portal from five places every quarter of an hour, and emails the owner when it fails or when spending climbs.*

- **The health check.** `/healthz` is open without sign-in. It answers "ok" (status 200) with how many seconds ago the last sync ran and the version, but only when the database answers within 3 seconds and the last sync is less than 2 hours old. Otherwise it answers "degraded" (status 503) and nothing else (`app/main.py`, `healthz`). So it catches both "the database is down" and "the sync has stopped".
- **Availability tests.** Azure Application Insights calls `/healthz` on each app every 15 minutes from five locations (UK South, UK West, North Europe, West Europe, France Central). A test passes only on status 200 with `"status":"ok"` in the body; it does not follow redirects, and it retries before calling a failure.
- **Alert email.** An **alert rule** fires when a test fails from one or more locations, and its **action group** emails the owner.
- **Budget alert.** A monthly budget of £15 emails the owner at 50, 80 and 100 percent of actual spending.
- **What is not collected.** The app sends no detailed telemetry from inside itself. Errors go to the server log with the error type only, never the details.

The settings are made by `infra/monitoring.sh` and `infra/monitoring.json`.

---

## Map of every file

**Top level**

| File | What it is |
|---|---|
| `README.md` | What the portal is, how to run it, what it costs and what it does not do yet. |
| `CONTRIBUTING.md` | Four house rules for anyone changing the code. |
| `check.sh` | One command that builds a fresh local database and runs the build check, the design lint and every test suite (`--quick` skips the browser suite). |
| `requirements.txt` | The exact versions of the Python packages the app needs. |
| `requirements-dev.txt` | The extra packages only the tests need. |
| `.gitignore` | Files git should never pick up, such as the local Python environment and settings files. |

**The app (`app/`)**

| File | What it is |
|---|---|
| `app/main.py` | The front door: every web address, the sign-in gate in front of each page, the error pages and the 30-minute sync timer. |
| `app/identity.py` | Works out who is calling from the sign-in header (or the local shim) and holds the tenant allow-list. |
| `app/db.py` | Every database conversation: the connection pool, the customer request transaction, the staff transaction and the audit writer. |
| `app/data.py` | The read-only queries behind each page. |
| `app/sync.py` | Copies the fixture snapshots into the customer tables and records what changed. |
| `app/cli.py` | The four operator commands: `bootstrap`, `migrate`, `reset` and `grant-staff`. |

**Interface (`app/templates/` and `app/static/`)**: every page, drawn in the look and motion carried over from the author's own iOS app. Each template lists at its top the values `app/main.py` passes it, already formatted.

| File | What it is |
|---|---|
| `app/templates/base.html` | The shell every page shares: theme, sidebar, phone tab bar, account panel ("who am I") and the footer with environment, version, privacy and "How it works". |
| `app/templates/_parts.html` | Small shared pieces: a line of facts joined by dots, the system-page layout, the back link. |
| `app/templates/_icons.html` | Every icon as one inline drawing set (Lucide, ISC licence). |
| `app/templates/overview.html` | The customer's home page: greeting, "Updated" stamp, headline numbers, next session and point of contact. |
| `app/templates/orders.html` | The customer's orders, one card each, open ones first. |
| `app/templates/order_detail.html` | One order and its lines; the order's reference travels in from the list. |
| `app/templates/products.html` | The customer's products, with format and price. |
| `app/templates/people.html` | The customer's contacts and learners (invented records, never sign-ins). |
| `app/templates/reports.html` | Attendance, completion and scores per programme, with two charts drawn on the server. |
| `app/templates/contact.html` | The point of contact, opened from the Overview card. |
| `app/templates/me.html` | "Who am I" as a page: shortened IDs, customer and role. |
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
| `app/static/app.js` | Small behaviours: numbers rolling to their value, the account panel, the theme control, the charts, the How It Works steps and the live staff page. |
| `app/static/transitions.js` | Page-to-page motion: drill in, go back or switch tab. |
| `app/static/favicon.svg`, `favicon.png`, `apple-touch-icon.png` | The portal's icon. |
| `app/static/icons-licence.txt` | The icon set's licence notice. |
| `docs/design.md` | The design system in words: tokens, motion and the rules the lint enforces. |

**Database (`migrations/`)**

| File | What it is |
|---|---|
| `migrations/0001_tables.sql` | Creates every table, with keys that tie each child row to its own customer. |
| `migrations/0002_isolation.sql` | Switches on row-level security everywhere and writes the policies and permissions that keep customers apart. |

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
| `checks/build_check.py` | Reads the database's own catalogue and fails, naming the object, if any isolation safeguard is missing. |
| `tests/conftest.py` | Gives every test run its own throwaway database with fresh passwords, loaded with snapshot 1. |
| `tests/test_db_isolation.py` | Proves, table by table, that one customer can never read or change another's rows. |
| `tests/test_build_check.py` | Breaks the database on purpose in over thirty ways and proves the build check catches each one. |
| `tests/test_routes.py` | Visits every web address the app has and proves each is either public or keeps customers apart. |
| `tests/test_request_flow.py` | Proves the whole request path: refusal, not yet assigned, audit after "not found", staff actions, sync and health. |
| `tests/test_audit.py` | Proves audit rows survive a failed request and that the app can write them but never read them. |
| `tests/test_sync.py` | Proves the reconcile applies exactly the snapshot 2 changes, runs one at a time, and that reset is quick and keeps users. |
| `tests/test_identity.py` | Proves the sign-in header reader, the allow-list and the local shim refuse everything they should. |
| `checks/design_lint.py` | Fails the build if any stylesheet or template outside `tokens.css` uses a raw colour, size, speed or other banned value. |
| `tests/test_design_browser.py` | Starts the real app and opens every page in Chromium, WebKit and Firefox at three widths in both themes, checking for sideways scroll, errors, layout shift, dead controls and motion rules. |
| `tests/fixtures/principal_synthetic.json` | An invented sign-in header in the platform's format, for the identity tests. |

**Pipeline (`.github/workflows/`)**

| File | What it is |
|---|---|
| `.github/workflows/ci.yml` | Runs every check and test on each pull request, and dry-runs the infrastructure scripts. |
| `.github/workflows/deploy.yml` | On each merge to `main`: tests, then migrate and deploy test, then, after approval, migrate and deploy prod. |

**Infrastructure (`infra/`)**

| File | What it is |
|---|---|
| `infra/README.md` | The order to run the scripts in, what each one creates, and what it costs. |
| `infra/lib.sh` | Shared helpers for the scripts: dry-run mode and hiding of IDs in any error text. |
| `infra/experiment.sh` | Builds the one-day sign-in experiment: a small web app with sign-in switched on. |
| `infra/app-registration.sh` | Creates the Microsoft sign-in registration and checks it asks for `openid`, `profile` and `email` only. |
| `infra/authsettings.json` | The sign-in settings for the platform, including the pages left open without sign-in. |
| `infra/environments.sh` | Builds test and prod: app plan, two web apps, two databases, firewall rules and the Key Vault. |
| `infra/azure_bootstrap.py` | Creates the three database roles and the database on Azure, whose admin is not a superuser. |
| `infra/sign-in.sh` | Switches on Microsoft sign-in for the test and prod apps. |
| `infra/monitoring.sh` | Sets up the availability tests, alert emails and the £15 budget. |
| `infra/monitoring.json` | The Azure template `monitoring.sh` deploys for the tests and alerts. |
| `infra/github-setup.sh` | Connects GitHub to Azure without a stored password and creates the two GitHub environments. |
| `infra/database-command.sh` | Runs `migrate`, `reset` or `grant-staff` against test or prod from the owner's machine. |
| `infra/redact_principal.py` | Turns a real sign-in header into a safe, invented test fixture. |
| `infra/demo-accounts-cleanup.sh` | Signs the two demo accounts out everywhere and deletes them. |
| `infra/teardown.sh` | Deletes everything the scripts built. |

**Documents (`docs/`)**

| File | What it is |
|---|---|
| `docs/how-it-works.md` | This tour. |
| `docs/explain-it.md` | The ten questions a reviewer is most likely to ask, with short answers and where to look. |
| `docs/database.md` | How the database keeps customers apart, in more depth. |
| `docs/decisions.md` | One line per design decision, with the reason. |
| `docs/ai-mistakes.md` | Every real mistake the AI agents made while building this, and how it was caught. |

---

## Glossary

**200, 401, 403, 404, 500, 503.** Status numbers a website sends with each page. 200: all is well. 401: you have not signed in. 403: signed in, but not allowed. 404: not found. 500: something broke on the server. 503: the service is not healthy right now.

**Action group.** An Azure list of who to tell when an alert fires; here, one email address.

**Advisory lock.** A named lock in PostgreSQL that the application chooses to take. Only one transaction can hold it at a time, so it stops two copies of the same job running together.

**Alert rule.** An Azure rule that watches a measurement, here the availability test results, and fires when it goes wrong.

**Allow-list.** A list of what is permitted; anything not on it is refused. Here, the organisations whose people may use the portal.

**App Service.** Microsoft Azure's service for running websites. The portal runs on it.

**App Service authentication.** A feature of App Service that handles signing in before a request reaches the app, so the app never handles passwords or sign-in tokens.

**App Service plan.** The machine, rented by the hour, that App Service runs the web apps on. Here one small plan (size B1) runs both test and prod.

**Application Insights.** Azure's monitoring service. Here it is used only for the availability tests.

**Audit log.** The table that records refusals, unassigned visits, "not found" requests, staff actions and syncs. The portal's logins can add rows but none can change or delete them.

**Availability test.** A check that Azure runs on a schedule from several places in the world, calling a web address and recording whether the answer was right.

**Azure.** Microsoft's cloud, where the test and prod environments run.

**Backend.** One running PostgreSQL process serving one connection. Tests check the "same backend" to prove a connection really was reused.

**Base64.** A way of writing any data as plain letters and digits. The sign-in header is written this way.

**Branch.** A separate line of work in git. Changes are made on a branch and merged into `main`.

**Budget.** An Azure spending limit that sends emails as spending approaches it. It does not stop anything.

**Build check.** `checks/build_check.py`: a program that inspects the database's own description of itself and fails the build if a safety rule is broken, naming the table or object.

**BYPASSRLS.** A database permission that lets a login ignore row-level security. No portal login has it.

**Canary.** A unique made-up word planted in one customer's data by a test. If it ever appears on another customer's page, data has leaked.

**Catalogue.** The database's own tables describing every table, policy, role and permission. The build check and the tests read it.

**CI (continuous integration).** Running every check automatically on each proposed change.

**Claim.** One fact about the signed-in person that Microsoft vouches for, such as their tenant ID or object ID.

**CLI.** Command-line interface: commands typed in a terminal, such as `python -m app.cli reset`.

**Commit.** One saved change in git, with an ID. The short commit ID is shown as the portal's version.

**Connection pool.** A few database connections kept open and lent to one request after another, which is faster than opening a new one each time.

**Connection string.** The address of a database together with the login name and password used to reach it.

**CRM.** Customer relationship management: a company's sales system, holding accounts, contacts and orders. Here it is pretend.

**Customer.** One of the invented client firms. Every customer table row belongs to exactly one customer.

**Customer table.** Any table whose rows belong to a customer and carry `customer_id`. All tables except four (users, membership, audit, sync status) and the migration record.

**Database function.** A small named piece of SQL stored in the database, such as `current_customer_id()`, which the policies call.

**Database setting.** A named value, such as `app.customer_id`, that the app sets inside a transaction for the policies to read.

**Dependencies.** The ready-made Python packages the app is built on, listed with exact versions in `requirements.txt`.

**Dry run.** Running a script so it prints what it would do without doing it.

**Environment (GitHub).** A named target in GitHub, here `test` and `prod`, with its own secrets and its own approval rule.

**Environment setting.** A named value the app reads when it starts, such as `ENV` or `DATABASE_URL`. Settings keep configuration and secrets out of the code.

**Firewall rule.** An entry on the database's firewall allowing one internet address to connect. Everything else is shut out.

**Fixture.** A file of invented data used in place of a real system or a real sign-in.

**Forced row-level security.** Row-level security that applies even to the table's owner, which it otherwise would not.

**Foreign key.** A rule that a column must point at an existing row in another table. Here every such link includes `customer_id`, so a row can never point at another customer's row.

**Git.** The tool that records every change to the files and who made it.

**GitHub Actions.** GitHub's service for running automated jobs, such as tests and deployments.

**Header.** A labelled line of information sent with a web request, alongside the page address.

**Health check.** The `/healthz` address, which reports whether the portal and its database are working.

**Job.** One block of steps in a GitHub Actions run, such as "migrate the test database".

**JSON.** A plain-text format for structured data, used by the fixture files and the health check.

**Key Vault.** Azure's locked store for secrets such as database passwords.

**Key Vault reference.** An app setting that, instead of holding a secret, points at a secret in Key Vault. The platform fetches it, so the secret never appears in the app's settings page.

**Local identity shim.** A stand-in for Microsoft sign-in, used only on a laptop, that plays invented users.

**Location.** One of Azure's data-centre regions, such as UK South. The portal runs in UK South only.

**Login.** A database role that can connect. The app's login is `portal_app`.

**Main.** The branch that holds the accepted version of the code. Every merge into it starts a deployment.

**Managed identity.** An identity Azure gives to a resource or a job, so it can prove who it is without a stored password.

**Membership.** The table saying which customer each person belongs to. It is the only source of access to customer data.

**Merge.** Accepting a reviewed change into the `main` branch.

**Microsoft Entra ID.** Microsoft's service that holds an organisation's work accounts and signs them in. Formerly called Azure Active Directory.

**Migration.** A numbered SQL file that changes the database's structure. Each is applied once, in order, and never undone.

**Object ID.** The permanent ID of one account within its organisation's directory.

**OIDC (OpenID Connect).** A standard way for one service to prove who it is to another using short-lived signed tokens instead of passwords. Here GitHub uses it to sign in to Azure.

**Pipeline.** The automated sequence of checks and deployments that every change goes through.

**Policy.** A rule attached to a table under row-level security, saying which rows a role may see or change.

**PostgreSQL.** The database the portal uses.

**Pull request.** A proposed change on GitHub, shown for checking before it is merged.

**Python.** The programming language the portal is written in.

**Reconcile.** Making the customer tables match a snapshot: adding, updating and removing rows as needed.

**Redirect.** A reply that sends the browser on to another address, such as the sign-in page.

**Repository.** The project's files and their full change history, kept on GitHub.

**Role.** A database login or a named set of permissions. The portal has three: `portal_owner`, `portal_app` and `portal_ops`.

**Roll back.** Undoing everything a transaction did, as if it never ran.

**Row-level security (RLS).** A PostgreSQL feature that filters every query on a table through a policy, so a login sees only the rows the policy allows.

**Schema.** The structure of the database: its tables, columns and rules.

**Secret.** A value that must not be shown, such as a password. GitHub hides secrets in its logs.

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

**Tenant.** One organisation's directory in Microsoft Entra ID. Each client firm signs in from its own tenant.

**Tenant ID.** The permanent ID of one organisation's directory.

**Token.** A short-lived signed message that proves who someone is. Microsoft issues them at sign-in; the platform keeps them, not the app.

**Transaction.** A group of database steps that either all happen or none do. Settings made "for this transaction only" vanish when it ends.

**Upstream.** The systems the data comes from, here the pretend CRM and learning platform.
