# TrendCraft

TrendCraft is the portal a training provider gives its corporate clients. It is live at https://trendcraft.hu, on invented data: three client firms, their people, orders, programmes and results. Each firm's people sign in with their own Microsoft work account and see only their own firm's orders, products, people, reports and point of contact. The database keeps the firms apart, tests prove it on every check run, and staff see refusals and probes on an audit page.

## What it proves

1. **The database can keep customers apart.** PostgreSQL row-level security filters every customer table by the one customer set for the request's transaction, taken from the caller's own memberships. The app's login cannot bypass it, so a query that forgets to filter, or asks for another customer's record, still gets only that customer's rows. A person with several customers works in one at a time; the choice is stored on their own database row and tied by a foreign key to their memberships, never taken from the browser.
2. **That can be proved, not just claimed.** Every isolation test first proves there is something to leak. The build check's 18 rules are run against 66 deliberately broken copies of the database and must name each defect. A new table is isolation-tested without anyone editing a list, and a new web route fails the build unless it is public or covered by an isolation case.
3. **One sign-in can serve several organisations.** Microsoft Entra sign-in is handled by App Service authentication, and the portal knows the caller only by tenant ID and object ID. A separate owner password route, `/owner/sign-in`, is also live.
4. **An allow-list of organisations plus staff-ticked memberships is enough access control** for a read-only portal: staff tick which customers each person may see, and a person with more than one switches between them in the rail.
5. **One owner directing AI coding agents can build and run it safely and cheaply:** every change checked on a real database by `./check.sh`, released by hand to one production environment, for about £23.50 a month at list price.

The test suite exercises 1 and 2 on every run. Assumption 4 is a design choice the tests illustrate. Assumptions 3 and 5 are shown by the live site; [`infra/README.md`](infra/README.md) records how it is built and released.

## How it was built and checked

One owner directed AI coding agents: the owner set the brief, the acceptance checks and every decision that mattered, and the agents wrote the code on separate branches. Independent reviews tried to break the database to see whether the checks noticed, and found the most serious defects that way. [`docs/defects-caught.md`](docs/defects-caught.md) lists the defects and how each was caught.

The checks cannot pass vacuously:

- each per-table isolation test first proves the other customer has rows in that table;
- the build check must name the defect in each of 66 broken copies of the database; dropping the orders isolation policy, for example, fails with `table public.orders: has no portal_app policy reading the customer setting for every command`;
- the customer tables and web routes are read from the live system at test time, so a new table is tested and a new route must be public or isolation-tested;
- connection-reuse tests assert they really ran on the same database process.

## Architecture

```mermaid
flowchart LR
    U["Browser"] -- "https://trendcraft.hu" --> S["App Service authentication"]
    S <--> E["Microsoft Entra ID"]
    S -- "request plus sign-in header, or the owner session" --> W["Web app: Python, FastAPI"]
    W -- "portal_app login, row-level security" --> D[("PostgreSQL Flexible Server")]
    W -- "the caller's own photo" --> G["Microsoft Graph"]
    K["Key Vault"] -- "database address and sign-in secrets" --> W
    F["Demo data snapshots in the repository"] -- "sync every 30 minutes" --> W
    M["Operator's Mac"] -- "deploy.sh: migrate and build check through a temporary firewall rule" --> D
    M -- "zip upload, then smoke test of /healthz" --> W
    M -- "tools/directory_profiles.py: People names and portraits" --> D
```
*One production environment in UK West: an App Service plan, the web app, a PostgreSQL server, a Key Vault and the uploaded TLS certificate for trendcraft.hu. There is no test environment, pipeline or monitoring resource; the app serves `/healthz` and every release smoke-tests it.*

[`docs/how-it-works.md`](docs/how-it-works.md) walks through sign-in, access, data and releases in plain English.

## Run it locally

You need Python 3.13 (3.12 or later works) and PostgreSQL 16 or later; the checks also use Node.js, npm and `jq`. On macOS, for example:

```bash
brew install python@3.13 postgresql@18 node jq && brew services start postgresql@18
./check.sh
```

`./check.sh` runs the build check, the design lint, the document pointer check, the infrastructure dry runs and every test suite against a throwaway local database, with no cloud resource (`--quick` skips the browser suite). The first run creates `.venv` and installs `requirements-dev.txt` into it. Set `PYTHON` to use another environment, or `ADMIN_DATABASE_URL` to use a PostgreSQL superuser login other than the local socket. The checks give the roles `portal_app` and `portal_owner` new random passwords on whichever server `ADMIN_DATABASE_URL` reaches, so a local demo on the same server needs its `bootstrap` line run again afterwards (no data is lost).

### Click through it

After `./check.sh` has made `.venv`, this builds a local database called `portal_demo`, names one invented staff user and starts the portal with two invented users. Any valid IDs work.

```bash
export ADMIN_DATABASE_URL="postgresql:///postgres"
export DATABASE_URL="postgresql://portal_app:local-app-password@/portal_demo"
export OWNER_DATABASE_URL="postgresql://portal_owner:local-owner-password@/portal_demo"
.venv/bin/python -m app.cli bootstrap
.venv/bin/python -m app.cli migrate
.venv/bin/python -m app.cli reset
PORTAL_STAFF_TENANT_ID=11111111-1111-4111-8111-111111111111 \
PORTAL_STAFF_OBJECT_ID=22222222-2222-4222-8222-222222222222 \
  .venv/bin/python -m app.cli grant-staff

export ENV=local PORTAL_ALLOWED_TENANTS=11111111-1111-4111-8111-111111111111
export PORTAL_LOCAL_IDENTITY="staff=11111111-1111-4111-8111-111111111111:22222222-2222-4222-8222-222222222222:Sam;client=11111111-1111-4111-8111-111111111111:33333333-3333-4333-8333-333333333333:Alex"
.venv/bin/python -m uvicorn app.main:app --port 8000
```

1. Open [the client switch](http://127.0.0.1:8000/local/switch/client): Alex is signed in but not yet assigned.
2. Open [the staff switch](http://127.0.0.1:8000/local/switch/staff), go to Admin and tick a customer for Alex.
3. Open the client switch again to see that customer's pages.
4. Back on Admin, tick a second customer for Alex and save: Alex now has the organisation switcher in the rail.

The local users work only when `ENV` is `local`, and the app refuses to start with them on Azure. To show a local account photo, name an image per local user before starting, for example `export PORTAL_LOCAL_PHOTOS="client=/path/to/alex.jpg"`.

The same access can be given from the command line. `grant-access` adds memberships (customer references as in `demo_data/crm_snapshot_1.json`, the first listed is where the person lands), and `mark-contractor` labels the person a contractor, which grants nothing (`unmark-contractor` clears it):

```bash
PORTAL_ACCESS_TENANT_ID=11111111-1111-4111-8111-111111111111 \
PORTAL_ACCESS_OBJECT_ID=33333333-3333-4333-8333-333333333333 \
PORTAL_ACCESS_CUSTOMERS=AC-EX7R9X,AC-9MQMC7 \
  .venv/bin/python -m app.cli grant-access
```

The portal opens in light mode; the Dark mode switch is in My account, under Appearance, and the choice is kept in a cookie. The public help page is the FAQ, at `/faq`.

## Deploy

There is no pipeline: a push to `main` starts nothing, and `./check.sh` is the gate, run by hand. Release a commit it passed from a clean `main`:

```bash
./check.sh
PORTAL_PREFIX=<prefix> infra/deploy.sh --checked-commit "$(git rev-parse HEAD)" prod
```

`deploy.sh` migrates and build-checks the database, checks sign-in is on, uploads a clean zip of the pinned commit and waits until `/healthz` reports that commit. The first build, schema changes, recovery, rollback and teardown are in [`infra/README.md`](infra/README.md).

## Running cost

About £23.50 a month at list price, for what exists now: the B1 App Service plan (£9.86), the B1ms PostgreSQL server (£10.44) and its 32 GiB of storage (£3.20), plus Key Vault reads (under 1p). The certificate, managed identity, sign-in registration and budget cost nothing at this scale. Prices and sources are in [`infra/README.md`](infra/README.md), "Cost".

## Prototype today, production target

| Area | Prototype today | Production target |
|---|---|---|
| App to database sign-in | A password, generated once and kept in Key Vault, reached through a Key Vault reference | Managed identity to the database, no password |
| Staff pages and the sync | Share the app's `portal_app` login and switch to `portal_ops` for one transaction at a time; the pool resets every returned connection | A separate login for staff and sync that the customer-facing app does not hold |
| Upstream data | Demo data snapshots in the repository stand in for the CRM and the learning platform | Real calls to those systems, with their credentials in Key Vault |
| Where the sync runs | A background thread in the web app, every 30 minutes, guarded by a database advisory lock | Its own scheduled job, separate from the web process |
| People directory | Names and portraits copied into the database by an operator refresh from the Mac | A scheduled directory sync |
| Environments and resilience | One production environment in one region (UK West): one small app plan, one burstable database server, no high availability | A separate test environment, zone-redundant database and app, a second region if the business needs it |
| Database network | Public endpoint with one firewall rule per app outbound address; the release and database scripts open a temporary rule for the Mac they run on | Private networking, no public database endpoint |
| Releases | Zip upload with a restart (a short outage), run by hand with `infra/deploy.sh`; `./check.sh` is not enforced; a schema change the running code cannot live with stops the app across the release; no automatic rollback | Deployment slots with a swap, an automated pipeline with a test stage and one approval, a rollback step |
| Monitoring | `/healthz` and the release smoke test; a monthly budget with emails at 50, 80 and 100 percent; no availability tests, alerts or telemetry | Availability tests, alerts to an on-call channel, application telemetry and a dashboard |
| Sign-in | A one-year client secret in Key Vault, and a separate owner password route | A certificate or federated credential; staff from a directory group or app role |
| TLS certificate | Uploaded by hand and renewed by hand; expires 26 February 2027 | A managed certificate that renews itself |
| Access model | Memberships per person and customer, ticked by staff; staff flag set by an operator command; tenant allow-list set by hand as an app setting | Allow-list under change control; access reviews and expiry dates on memberships |
| Audit log | In the same database; the app and staff roles can add rows but not change or delete them, while the owner login used for migrations is not restricted; no retention rule | Also copied to a separate write-once store with a set retention |
| Customer writes | No customer page changes customer data; each request records the person's last-seen time, and some add an audit row | Write paths, each with its own policy and tests |
| Abuse protection | No rate limiting | Rate limits at the platform edge |

## Known limits

- The database server's admin login can grant itself the portal roles or reset their passwords. That is an operator power outside the app; the build check stops only the portal's own roles from gaining access.
- The app's login may switch to the staff role `portal_ops`; the app does so only for one transaction on staff pages and the sync ([`docs/database.md`](docs/database.md)).
- Sign-in from a second organisation's tenant is untested: there is no second tenant.
- Not every refusal is an audit row: a missing or unreadable sign-in header goes to the server log only, and a staff form naming an unknown user or customer gets the not-found page with no row. The audit row for a missing order keeps up to 200 characters of what was typed in the address.
- The server log records the error type and the request path; the platform's own log may hold more.
- The staff page's customer picker is the browser's native select, which can cut a customer name longer than about 30 characters.
- Without JavaScript the phone's account menu does not open, so on a phone the organisation switcher needs JavaScript; from 768px wide it works without.
- Without JavaScript, a page brought back by the browser's Back button is shown as the browser kept it; with JavaScript it stays blank until a fresh request confirms it still belongs to the customer being worked in.
- `requirements.txt` pins the ten runtime packages; their own dependencies resolve at install time.

## Documents

- [`docs/how-it-works.md`](docs/how-it-works.md): a plain-English tour of sign-in, access, data and releases.
- [`docs/database.md`](docs/database.md): how the database keeps customers apart, and every migration.
- [`docs/explain-it.md`](docs/explain-it.md): the questions a reviewer is likely to ask, with where to look.
- [`docs/decisions.md`](docs/decisions.md): the design decisions and their reasons.
- [`docs/defects-caught.md`](docs/defects-caught.md): defects found during the build and how each was caught.
- [`DESIGN.md`](DESIGN.md) and [`docs/design.md`](docs/design.md): the design system and how it is built and enforced.
- [`infra/README.md`](infra/README.md): building, releasing and removing the Azure environment.
- [`CONTRIBUTING.md`](CONTRIBUTING.md): how to change it.
