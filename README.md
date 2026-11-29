# TrendCraft

TrendCraft is the portal a training provider gives its corporate clients: each client firm's people sign in with their own Microsoft work account and see only their own firm's orders, courses, people, reports and point of contact. It runs at https://trendcraft.hu on invented data for three firms.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/screens/overview-dark.png">
  <img src="docs/img/screens/overview.png" width="100%" alt="Overview page: learners in progress, completions, average attendance and days left, two running programmes with their progress, learners in progress by role and the point of contact.">
</picture>

## What it shows

1. **The database keeps customers apart.** PostgreSQL row-level security filters every customer table by the one customer set for the request's transaction, taken from the caller's own memberships and never from the browser. The app's login cannot bypass it, so a query that forgets to filter, or asks for another customer's record, still gets only that customer's rows.
2. **That is tested, and the tests cannot pass on nothing.** Every per-table isolation test first proves the other customer has rows to leak. The build check (`checks/build_check.py`) must name the defect in each of a set of deliberately broken copies of the database. Customer tables and web routes are read from the running system at test time, so a new table is tested without anyone editing a list, and a new route fails the checks unless it is public or covered by an isolation case.
3. **One sign-in can serve several organisations.** Microsoft Entra sign-in runs through App Service authentication, and the portal knows each caller only by tenant ID and object ID. The multi-organisation registration, the organisations issuer and a two-tenant allow-list are live. A sign-in from a second organisation depends on that organisation's user consent setting and has not yet been run through Cloudflare. A separate password route, `/owner/sign-in`, exists for staff access without Microsoft sign-in: it is off unless its setting is present, allows five failed attempts per address in 15 minutes and issues a signed three-hour cookie (`app/owner_auth.py`).
4. **An allow-list of organisations plus staff-ticked memberships is enough access control** for a read-only portal. A person with more than one customer works in one at a time and switches in the rail.
5. **One owner directing AI coding agents can build and run it cheaply:** every change checked on a real database by `./check.sh`, released by hand to one production environment, for about £23.50 a month at list price.

The tests prove 1 and 2 on every run of `./check.sh`. 3 is live as far as stated above. 4 is a design choice the tests illustrate, and 5 is shown by the live site.

## Architecture

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/architecture-dark.svg">
  <img src="docs/img/architecture.svg" width="100%" alt="Architecture: a browser reaches trendcraft.hu through the Cloudflare proxy; on Azure, App Service authentication signs people in with Microsoft Entra ID and passes requests to the web app, which takes the caller from the identity header or a password session, reads PostgreSQL under row-level security, takes the database address and sign-in secrets from Key Vault and asks Microsoft Graph for the caller's own photo; releases and the database jobs (migrations and the directory copy) run from the operator's Mac.">
</picture>

A browser reaches the web app through the Cloudflare proxy and App Service authentication, which signs people in with Microsoft Entra ID. The web app takes the caller from the identity header or a password session, reads PostgreSQL as `portal_app` under row-level security, gets the database address and sign-in secrets from Key Vault and the caller's own photo from Microsoft Graph. Releases, migrations and the People directory copy are run by hand from the operator's Mac.

There is one production environment, in UK West: an App Service plan, the web app, a PostgreSQL server, a Key Vault and the uploaded TLS certificate for trendcraft.hu. There is no test environment, pipeline or monitoring resource; the app serves `/healthz` and every release smoke-tests it. [`docs/how-it-works.md`](docs/how-it-works.md) walks through sign-in, access, data and releases in plain English.

## Run it locally

You need Python 3.13 (3.12 or later works) and PostgreSQL 16 or later; the checks also use Node.js, npm and `jq`. On macOS, for example:

```bash
brew install python@3.13 postgresql@18 node jq && brew services start postgresql@18
./check.sh
```

The first run creates `.venv` and installs `requirements-dev.txt` into it. Then this builds a local database called `portal_demo`, names one invented staff user and starts the portal with two invented users (any valid IDs work):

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

The local users work only when `ENV` is `local`, and the app refuses to start with them on Azure. To show a local account photo, name an image per local user before starting, for example `export PORTAL_LOCAL_PHOTOS="client=/path/to/alex.jpg"`. The Dark mode switch is in My account, under Appearance; the public help page is `/faq`.

The same access can be given from the command line. `grant-access` adds memberships (customer references as in `demo_data/crm_snapshot_1.json`; the first listed is where the person lands), and `mark-contractor` labels the person a contractor, which grants nothing (`unmark-contractor` clears it):

```bash
PORTAL_ACCESS_TENANT_ID=11111111-1111-4111-8111-111111111111 \
PORTAL_ACCESS_OBJECT_ID=33333333-3333-4333-8333-333333333333 \
PORTAL_ACCESS_CUSTOMERS=AC-EX7R9X,AC-9MQMC7 \
  .venv/bin/python -m app.cli grant-access
```

## Checks

`./check.sh` is the only gate: a push to `main` starts nothing. Against a throwaway local database and with no cloud resource it runs the JavaScript type check, the build check, the design lint, the document pointer check, the infrastructure dry runs, every test suite and then the browser suite in Chromium, WebKit and Firefox (`--quick` skips the browser suite). Set `PYTHON` to use another environment, or `ADMIN_DATABASE_URL` to use a PostgreSQL superuser login other than the local socket. The checks give `portal_app` and `portal_owner` new random passwords on whichever server that reaches, so a local demo on the same server needs its `bootstrap` line run again afterwards (no data is lost).

The isolation checks are built so they cannot pass vacuously:

- each per-table isolation test first proves the other customer has rows in that table;
- the build check must name the defect in each broken copy of the database; dropping the orders isolation policy, for example, fails with `table public.orders: has no portal_app policy reading the customer setting for every command`;
- the customer tables and web routes are read from the running system at test time;
- connection-reuse tests assert they really ran on the same database process.

The code was written by AI coding agents under one owner's brief, acceptance checks and decisions. Independent reviews tried to break the database to see whether the checks noticed; [`docs/defects-caught.md`](docs/defects-caught.md) lists what they found and how each was caught.

## Deploy

From a clean `main` that `./check.sh` passed: `PORTAL_PREFIX=<prefix> infra/deploy.sh --checked-commit "$(git rev-parse HEAD)" prod` migrates and build-checks the database, checks sign-in is on, uploads a zip of that commit and waits until `/healthz` reports it. First build, schema changes, rollback and teardown: [`infra/README.md`](infra/README.md).

## Running cost

About £23.50 a month at list price: the B1 App Service plan (£9.86), the B1ms PostgreSQL server (£10.44) and its 32 GiB of storage (£3.20), plus Key Vault reads (under 1p). The certificate, managed identity, sign-in registration and budget cost nothing at this scale. Prices and sources: [`infra/README.md`](infra/README.md#cost).

## Prototype today, production target

| Area | Prototype today | Production target |
|---|---|---|
| App to database sign-in | A password, generated once and kept in Key Vault, reached through a Key Vault reference | Managed identity to the database, no password |
| Staff pages and the sync | Share the app's `portal_app` login and switch to `portal_ops` for one transaction at a time; the pool resets every returned connection | A separate login for staff and sync that the customer-facing app does not hold |
| Upstream data | Demo data snapshots in the repository stand in for the CRM and the learning platform | Real calls to those systems, with their credentials in Key Vault |
| Where the sync runs | A background thread in the web app, every 30 minutes, guarded by a database advisory lock | Its own scheduled job, separate from the web process |
| People directory | Names and portraits copied into the database by an operator refresh from the Mac | A scheduled directory sync |
| Environments and resilience | One production environment in one region (UK West): one small app plan, one burstable database server, no high availability | A separate test environment, zone-redundant database and app, a second region if the business needs it |
| Public address | trendcraft.hu goes through the Cloudflare proxy; the App Service address still answers directly | The web app accepts traffic from the proxy only |
| Database network | Public endpoint with one firewall rule per app outbound address; the release and database scripts open a temporary rule for the Mac they run on | Private networking, no public database endpoint |
| Releases | Zip upload with a restart (a short outage), run by hand with `infra/deploy.sh`; `./check.sh` is not enforced; a schema change the running code cannot live with stops the app across the release; no automatic rollback | Deployment slots with a swap, an automated pipeline with a test stage and one approval, a rollback step |
| Monitoring | `/healthz` and the release smoke test; a monthly budget with emails at 50, 80 and 100 percent; no availability tests, alerts or telemetry | Availability tests, alerts to an on-call channel, application telemetry and a dashboard |
| Sign-in | A one-year client secret in Key Vault, and optional password accounts at `/owner/sign-in` | A certificate or federated credential; staff from a directory group or app role |
| TLS certificate | Uploaded by hand and renewed by hand; expires 26 February 2027 | A managed certificate that renews itself |
| Access model | Memberships per person and customer, ticked by staff; staff flag set by an operator command; tenant allow-list set by hand as an app setting | Allow-list under change control; access reviews and expiry dates on memberships |
| Audit log | In the same database; the app and staff roles can add rows but not change or delete them, while the owner login used for migrations is not restricted; no retention rule | Also copied to a separate write-once store with a set retention |
| Customer writes | No customer page changes customer data; each request records the person's last-seen time, and some add an audit row | Write paths, each with its own policy and tests |
| Abuse protection | The owner password form allows five failed attempts per address in 15 minutes (`app/owner_auth.py`); other routes have no rate limiting | Rate limits at the platform edge |

## Known limits

- The database server's admin login can grant itself the portal roles or reset their passwords. That is an operator power outside the app; the build check stops only the portal's own roles from gaining access.
- The app's login may switch to the staff role `portal_ops`; the app does so only for one transaction on staff pages and the sync ([`docs/database.md`](docs/database.md)).
- Nobody from a second organisation has signed in yet: whether they can depends on their organisation's user consent setting, which cannot be seen from outside. A signed-in visit through the Cloudflare proxy has not yet been run either.
- The password form's attempt count lives in the memory of the one web process, so a restart clears it.
- The password form counts attempts per connecting address; through the Cloudflare proxy that is a Cloudflare edge address, so visitors behind one edge share a count.
- Not every refusal is an audit row: a missing or unreadable sign-in header goes to the server log only, and a staff form naming an unknown user or customer gets the not-found page with no row. The audit row for a missing order keeps up to 200 characters of what was typed in the address.
- The server log records the error type and the request path; the platform's own log may hold more.
- The staff page's customer picker is the browser's native select, which can cut a customer name longer than about 30 characters.
- Without JavaScript the phone's account menu does not open, so on a phone the organisation switcher needs JavaScript; from 768px wide it works without.
- Without JavaScript, a page brought back by the browser's Back button is shown as the browser kept it; with JavaScript it stays blank until a fresh request confirms it still belongs to the customer being worked in.
- `requirements.txt` pins the eleven runtime packages; their own dependencies resolve at install time.

## Licence

MIT, in [`LICENSE`](LICENSE). The fonts, icons and Python packages TrendCraft uses, with their licences, are in [`THIRD-PARTY-NOTICES.md`](THIRD-PARTY-NOTICES.md).

## Documents

- [`docs/how-it-works.md`](docs/how-it-works.md): a plain-English tour of sign-in, access, data and releases.
- [`docs/database.md`](docs/database.md): how the database keeps customers apart, and every migration.
- [`docs/security.md`](docs/security.md): how customer data is protected, section by section, with the code and tests that show it.
- [`docs/explain-it.md`](docs/explain-it.md): the questions a reviewer is likely to ask, with where to look.
- [`docs/decisions.md`](docs/decisions.md): the design decisions and their reasons.
- [`docs/defects-caught.md`](docs/defects-caught.md): defects found during the build and how each was caught.
- [`DESIGN.md`](DESIGN.md) and [`docs/design.md`](docs/design.md): the design system, and how it is built and enforced.
- [`infra/README.md`](infra/README.md): building, releasing and removing the Azure environment.
- [`CONTRIBUTING.md`](CONTRIBUTING.md): how to change it.
- [`SECURITY.md`](SECURITY.md): how to report a vulnerability.
- [`LICENSE`](LICENSE) and [`THIRD-PARTY-NOTICES.md`](THIRD-PARTY-NOTICES.md): the licence and the third-party notices.
