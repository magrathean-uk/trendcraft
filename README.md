# TrendCraft

TrendCraft is a training portal for corporate clients. Users sign in with a Microsoft work account and can access orders, courses, people, reports and their training contact for each assigned customer. The [live demonstration](https://trendcraft.hu) uses fictional data for three firms.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/screens/overview-dark.png">
  <img src="docs/img/screens/overview.png" width="100%" alt="Overview page: learners in progress, completions, average attendance and days left, two running programmes with their progress, learners in progress by role and the point of contact.">
</picture>

## Capabilities

- **Customer isolation.** PostgreSQL row-level security enforces customer scope for each transaction. The application derives that scope from the user's memberships, and its database role cannot bypass the policies.
- **Isolation testing.** Integration tests verify that another customer has records before checking those records are inaccessible. The build check validates database policy configuration. Route tests require every new route to be public or covered by an isolation case.
- **Multi-organisation sign-in.** Azure App Service handles Microsoft Entra ID authentication. TrendCraft identifies each user by tenant ID and object ID, then checks tenant eligibility and customer memberships. When password access is configured, the home page also offers **Admin sign in**.
- **Customer and staff access.** Users with several memberships can switch between assigned organisations, one at a time. Staff manage customer assignments and account status in Admin. Operations contains the audit log and data synchronisation controls.

## Architecture

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/architecture-dark.svg">
  <img src="docs/img/architecture.svg" width="100%" alt="TrendCraft architecture showing browser requests through Cloudflare and Azure App Service, authentication with Microsoft Entra ID, PostgreSQL row-level security, Key Vault configuration, Microsoft Graph and the release workstation.">
</picture>

Cloudflare proxies requests to Azure App Service. The application uses the App Service identity header or its password session, queries PostgreSQL as `portal_app` under row-level security and uses Microsoft Graph to retrieve the signed-in user's profile photo. App Service resolves database and sign-in settings through Key Vault. Users run releases and directory imports from a workstation.

The production environment runs in Azure UK West. Deployments verify `/healthz` and confirm that protected routes still require sign-in. See [How it works](docs/how-it-works.md) for the authentication, authorisation, data synchronisation and deployment workflows.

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

Run `./check.sh` on the intended commit from a clean `main` checkout. Then run `PORTAL_PREFIX=<prefix> infra/deploy.sh --checked-commit "$(git rev-parse HEAD)" prod`. The command applies and validates migrations, confirms sign-in is required, uploads the pinned commit and verifies the running version. See the [infrastructure guide](infra/README.md) for setup, schema changes, recovery and rollback.

## Running cost

About £23.50 a month at list price: the B1 App Service plan (£9.86), the B1ms PostgreSQL server (£10.44) and its 32 GiB of storage (£3.20), plus Key Vault reads (under 1p). The certificate, managed identity, sign-in registration and budget cost nothing at this scale. Prices and sources: [`infra/README.md`](infra/README.md#cost).

## Prototype today, production target

| Area | Prototype today | Production target |
|---|---|---|
| App to database sign-in | A password, generated once and kept in Key Vault, reached through a Key Vault reference | Managed identity to the database, no password |
| Staff pages and the sync | Share the app's `portal_app` login and switch to `portal_ops` for one transaction at a time; the pool resets every returned connection | A separate login for staff and sync that the customer-facing app does not hold |
| Upstream data | Demo data snapshots in the repository stand in for the CRM and the learning platform | Real calls to those systems, with their credentials in Key Vault |
| Where the sync runs | A background thread in the web app, every 30 minutes, guarded by a database advisory lock | Its own scheduled job, separate from the web process |
| People directory | Manual refresh of names and portraits from Microsoft Entra ID | A scheduled directory sync |
| Environments and resilience | One production environment in one region (UK West): one small app plan, one burstable database server, no high availability | A separate test environment, zone-redundant database and app, a second region if the business needs it |
| Public address | trendcraft.hu goes through the Cloudflare proxy; the App Service address still answers directly | The web app accepts traffic from the proxy only |
| Database network | Public endpoint restricted to App Service outbound addresses and a temporary rule for the workstation during maintenance | Private networking, no public database endpoint |
| Releases | Zip upload with a restart (a short outage), run by hand with `infra/deploy.sh`; `./check.sh` is not enforced; a schema change the running code cannot live with stops the app across the release; no automatic rollback | Deployment slots with a swap, an automated pipeline with a test stage and one approval, a rollback step |
| Monitoring | `/healthz` and the post-deployment checks; a monthly budget with emails at 50, 80 and 100 percent; no availability tests, alerts or telemetry | Availability tests, alerts to an on-call channel, application telemetry and a dashboard |
| Sign-in | A one-year client secret in Key Vault, and optional password accounts at `/owner/sign-in` | A certificate or federated credential; staff from a directory group or app role |
| TLS certificate | Uploaded by hand and renewed by hand; expires 26 February 2027 | A managed certificate that renews itself |
| Access model | Memberships per person and customer, ticked by staff; staff flag set by a command; tenant allow-list set by hand as an app setting | Allow-list under change control; access reviews and expiry dates on memberships |
| Audit log | In the same database; the app and staff roles can add rows but not change or delete them, while the owner login used for migrations is not restricted; no retention rule | Also copied to a separate write-once store with a set retention |
| Customer writes | No customer page changes customer data; each request records the person's last-seen time, and some add an audit row | Write paths, each with its own policy and tests |
| Abuse protection | The owner password form allows five failed attempts per address in 15 minutes (`app/owner_auth.py`); other routes have no rate limiting | Rate limits at the platform edge |

## Known limits

- The database server's admin login can grant itself the portal roles or reset their passwords. That is an administrative privilege outside the app; the build check stops only the portal's own roles from gaining access.
- The app's login may switch to the staff role `portal_ops`; the app does so only for one transaction on staff pages and the sync ([`docs/database.md`](docs/database.md)).
- Authenticated pages have been verified through Cloudflare with an existing session. A fresh Microsoft sign-in through Cloudflare and sign-in from a second organisation remain unverified.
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
