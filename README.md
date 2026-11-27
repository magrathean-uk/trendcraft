# Client portal slice

A thin customer portal on fictional data. Several client organisations sign in to the same portal with their own Microsoft work accounts, and each sees only its own orders, products, people, reports and point of contact. The separation is enforced in the database (PostgreSQL row-level security on every customer table), checked by tests that were shown to fail against 60 deliberately broken versions of the database, and visible to staff on an audit page listing the newest refused organisations, unassigned visits, requests for an order the person may not see, staff actions (including refused staff-page visits) and syncs. The three client firms, their people and their orders are all invented.

Start with [`docs/how-it-works.md`](docs/how-it-works.md) for a plain-English tour, or [`docs/explain-it.md`](docs/explain-it.md) for the questions a reviewer is likely to ask.

## The assumptions it tests

1. **The database can keep customers apart.** The app sets the customer for each request's transaction from the caller's own membership row, and the database filters every customer table by it. The app's login cannot bypass row-level security, so a customer query that forgets to filter, or asks for another customer's record, still gets only that customer's rows. The same login may switch to the staff role, which the app does only on staff pages and the sync (a known limit, [`docs/database.md`](docs/database.md)).
2. **That can be proved, not just claimed.** Every isolation test first proves there is something to leak; the build check is shown to fail on each of 60 deliberate defects; a new table is checked and isolation-tested without anyone editing a list, and a new web route fails the build unless it is public or covered by an isolation case.
3. **People from several organisations can sign in through one Microsoft sign-in, handled by the hosting platform.** The app never handles passwords or tokens, asks only for `openid`, `profile` and `email`, and uses only the tenant ID and object ID to decide anything.
4. **An allow-list of organisations plus one staff-assigned membership per person is enough access control** for a read-only client portal.
5. **One owner directing AI coding agents can build and run it safely and cheaply:** every change tested on a real database, prod gated on the owner's approval, an alert in Azure when it is down, for about £52 a month at list price.

Assumptions 1 and 2 are exercised by the test suite on every change; assumption 4 is a design choice the tests illustrate rather than prove. Assumptions 3 and 5 depend on Azure: test and prod were built with the scripts on 25 and 26 November 2026, and [`infra/README.md`](infra/README.md) records what the live run showed and what is still open.

## Architecture

```mermaid
flowchart LR
    U["Browser"] --> S["App Service sign-in"]
    S <--> E["Microsoft Entra ID"]
    S -- "request plus sign-in header" --> W["Web app: Python, FastAPI"]
    W -- "portal_app login, row-level security" --> D[("PostgreSQL Flexible Server")]
    K["Key Vault"] -- "portal_app database address and sign-in secret" --> W
    F["Fixture snapshots in the repository"] --> W
    G["GitHub Actions"] -- "OIDC: migrate as portal_owner, then deploy" --> D
    G -- "OIDC: deploy" --> W
    A["Availability tests"] -- "/healthz every 15 minutes" --> W
    A -- "on failure" --> M["Alert rule: fires and resolves in Azure"]
```
*One web app and one database per environment (test and prod), both in UK West; the app sees only the rows the database allows.*

## Run it locally

The portal needs Python 3.13 (3.12 or later works) and PostgreSQL 16 or later running locally. The checks also use Node.js and npm. For example, on macOS:

```bash
brew install python@3.13 postgresql@18 node && brew services start postgresql@18
```

Then one command runs the build check and every test suite against a throwaway local database, with no cloud resource:

```bash
./check.sh
```

The first run creates a private Python environment in `.venv` (ignored by git) and installs `requirements-dev.txt` into it; later runs reuse it. Set `PYTHON` to use another environment, or `ADMIN_DATABASE_URL` to point at a PostgreSQL superuser login other than the local socket.

The JavaScript check uses a pinned TypeScript compiler and the strict settings in [jsconfig.json](jsconfig.json). The compiler emits no files. FastAPI still serves the original JavaScript directly.

`./check.sh` and the test suites use the role names `portal_app` and `portal_owner` and give them new random passwords on whichever server `ADMIN_DATABASE_URL` reaches. If the local demo below runs on the same server, its logins fail the next time it opens a database connection; run its `bootstrap` line again to put the demo's passwords back (no data is lost), or point `ADMIN_DATABASE_URL` at a separate server.

### Click through it in a browser

After `./check.sh` has made `.venv`, this builds a local database called `portal_demo`, names one invented staff user, and starts the portal with two invented users you can switch between. The IDs are made up; any valid IDs work.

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

Open [the client switch](http://127.0.0.1:8000/local/switch/client) first. Alex is signed in but not yet assigned. Visit [the staff switch](http://127.0.0.1:8000/local/switch/staff), open Admin and assign Alex to a customer. Visit the client switch again to see that customer's pages. The local users work only when `ENV` is `local` and the app refuses to start with them on Azure.

In People, search for a contact or learner and open their profile. Learner enrolments link to programme rosters, which are also available from Reports and the running programmes on Overview. A course in Products opens its related orders and programmes. Order receipts link to the courses on their lines. Open My account from the account button to find help, privacy and your own Support details. The portal follows your device's light or dark appearance.

## Monthly running cost

About £51.73 a month for both environments at list price: one Linux B1 App Service plan shared by the test and prod apps, two Burstable B1ms PostgreSQL servers, all in UK West, and the availability tests. A £15 monthly budget has thresholds at 50, 80 and 100 percent, so the plan is to tear everything down early rather than run a full month.

Both environments (test and prod), at Microsoft's public list prices for UK West in GBP (identical to UK South for every item here), read on 25 November 2026. One month is 730 hours; no VAT. Source and detail: [`infra/README.md`](infra/README.md), "Cost of the two environments".

| Item | List price | Per month |
|---|---|---|
| App Service plan, Linux B1, shared by both apps | 1.35p per hour | £9.86 |
| PostgreSQL Flexible Server compute, Burstable B1ms, two servers | 1.43p per hour each | £20.88 |
| PostgreSQL storage, 32 GiB per server, two servers | 10p per GB per month | £6.40 |
| PostgreSQL backup storage | free up to the provisioned storage | nil |
| Standard availability tests: 2 tests, 5 locations, every 15 minutes (29,200 runs) | 0.05p per run | £14.60 |
| Key Vault, a handful of reads | 2.26p per 10,000 operations | under £0.01 |
| Application Insights and Log Analytics, availability results only | first 5 GB a month free | nil |
| Alert rules, action group email, budget, managed identities, sign-in registrations | no charge at this scale | nil |
| **Total** | | **about £51.73** |

The budget has thresholds at 50, 80 and 100 percent of £15 a month, in the subscription's billing currency, and covers the whole subscription rather than only the portal's resources. The plan is to tear everything down well before the 100 percent mark (`infra/teardown.sh`).

## Prototype today, production target

| Area | Prototype today | Production target |
|---|---|---|
| App to database sign-in | A password, generated once and kept in Key Vault, reached through a Key Vault reference | Managed identity to the database, no password. Not built |
| Staff pages and the sync | Share the app's `portal_app` login and switch to `portal_ops` for one transaction at a time; the pool resets every returned connection | A separate login for staff and sync that the customer-facing app does not hold, so app code cannot switch at all |
| Upstream data | Fixture snapshots in the repository stand in for the CRM and the learning platform | Real calls to those systems, with their credentials in Key Vault |
| Where the sync runs | A background thread in the web app, every 30 minutes, guarded by a database advisory lock | Its own scheduled job, separate from the web process |
| Region and resilience | One region (UK West); one small app plan shared by test and prod; one burstable database server per environment, no high availability | Zone-redundant database and app, separate plans for test and prod, a second region if the business needs it |
| Database network | Public endpoint with one firewall rule per app outbound address; the pipeline opens a temporary rule for its runner | Private networking, no public database endpoint |
| Deployment | Zip deploy with a restart (a short outage); two approvals per prod release; no automatic rollback | Deployment slots with a swap, one approval, a rollback step |
| Access model | One customer per person; staff flag set by an operator command; tenant allow-list set by hand as an app setting | Staff from a directory group or app role; allow-list under change control; several memberships if needed |
| Audit log | In the same database; the app and staff roles can add rows but not change or delete them, while the owner login used for migrations is not restricted; no retention rule | Also copied to a separate write-once store with a set retention |
| Monitoring | Availability tests and an alert rule that fires and resolves in Azure; notifications are not delivered in this demo; no telemetry from inside the app | Application telemetry, log-based alerts and a dashboard |
| Sign-in secret | A one-year client secret per app, kept in Key Vault | A certificate or federated credential instead of a secret |
| Customer writes | No customer page changes customer data; each request records the person's last-seen time, and some add an audit row | Write paths, each with its own policy and tests |
| Abuse protection | No rate limiting | Rate limits at the platform edge |

## Known limits

- The database server's admin login can grant itself the portal roles or reset their passwords. That is an operator power on the server, outside the app; the build check only stops the portal's own roles from gaining access.
- The app's login may switch to the staff role `portal_ops`; the app does so only for one transaction on staff pages and the sync ([`docs/database.md`](docs/database.md)).
- One Azure region (UK West), one small app plan shared by test and prod, no high availability.
- Sign-in from a second organisation's tenant is untested: there is no second tenant.
- Alert and budget notifications are not delivered in this demo. Microsoft does not deliver its service mail to a domain registered in an unlicensed tenant, so the alert is seen in Azure only. Production would route the action group to the on-call channel.
- The customer picker on the staff page is the browser's native select, which can cut a customer name longer than about 30 characters.
- The sign-in trial code that captured the real sign-in header was removed after use; only its redacted header (`tests/fixtures/principal_captured.json`) and its results ([`infra/README.md`](infra/README.md)) remain.
- Not every refusal is an audit row: a missing or unreadable sign-in header is written to the server log only, and a staff form with an unknown user or customer gets the not-found page with no row. The staff page shows the newest 12 rows.
- The audit row for a missing order keeps up to 200 characters of what was typed in the address, which could be anything a person types there.
- The server log records the error type and the request path; the platform's own log may hold more.
- `requirements.txt` pins the eight packages the app names; the packages they pull in are not pinned.
- A push to `main` runs the full test suite once; a pull request run beforehand is the practice, not enforced by a branch rule. The owner approves prod and may approve their own change.
- `./check.sh` resets the local `portal_app` and `portal_owner` passwords (see "Run it locally").

## How it was built

One owner directing AI coding agents: the owner set the brief, the acceptance checks and every decision that mattered, and agents wrote the code in separate branches. Independent agent reviews tested the safety checks by deliberately breaking the database, and found the most serious defects that way. [`docs/decisions.md`](docs/decisions.md) records each design decision and its reason; [`docs/ai-mistakes.md`](docs/ai-mistakes.md) records the agent defects found and recorded during the build, and how each was caught.

The checks are built so they cannot pass vacuously:

- each per-table isolation test first proves the other customer has rows in that table;
- the build check is run against 60 deliberately broken versions of the database and must name each defect;
- the list of customer tables and the list of web routes are read from the live system at test time, so a new table is tested and a new route must be public or isolation-tested, or the build fails;
- connection-reuse tests assert they really ran on the same database process, or fail.

Red build: [a CI run on a branch whose only change drops the orders isolation policy](https://github.com/magrathean-uk/client-portal-slice/actions/runs/45652517011) fails at the build check with `table public.orders: has no portal_app policy reading the customer setting for every command`. The branch is never merged.
