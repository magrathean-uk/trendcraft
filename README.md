# Client portal slice

A thin customer portal on fictional data. Several client organisations sign in to the same portal with their own Microsoft work accounts, and each sees only its own orders, products, people, reports and point of contact. The separation is enforced by the database itself (PostgreSQL row-level security), tested so the tests cannot pass when it is broken, and visible to staff on an audit page that shows every refusal and every request for a record the person may not see. The three client firms, their people and their orders are all invented.

Start with [`docs/how-it-works.md`](docs/how-it-works.md) for a plain-English tour, or [`docs/explain-it.md`](docs/explain-it.md) for the questions a reviewer is likely to ask.

## The assumptions it tests

1. **The database alone can keep customers apart.** The app logs in as an ordinary database user that cannot skip row-level security, so a mistake in the app's own queries cannot show one customer another's rows.
2. **That can be proved, not just claimed.** Every isolation test first proves there is something to leak; a build check fails on each of 32 deliberate defects; a new table or a new page is tested automatically or fails the build.
3. **People from several organisations can sign in through one Microsoft sign-in, handled by the hosting platform.** The app never handles passwords or tokens, asks only for `openid`, `profile` and `email`, and uses only the tenant ID and object ID to decide anything.
4. **An allow-list of organisations plus one staff-assigned membership per person is enough access control** for a read-only client portal.
5. **One owner directing AI coding agents can build and run it safely and cheaply:** every change tested on a real database, prod gated on the owner's approval, an email when it is down, for about £52 a month at list price.

Assumptions 1, 2 and 4 are proved by the test suite on every change. Assumptions 3 and 5 depend on Azure: as of 25 November 2026 the Azure scripts were written and dry-run tested, and [`infra/README.md`](infra/README.md) lists exactly what only the first real run can confirm.

## Architecture

```mermaid
flowchart LR
    U["Browser"] --> S["App Service sign-in"]
    S <--> E["Microsoft Entra ID"]
    S -- "request plus sign-in header" --> W["Web app: Python, FastAPI"]
    W -- "portal_app login, row-level security" --> D[("PostgreSQL Flexible Server")]
    K["Key Vault"] -- "database address for portal_app only" --> W
    F["Fixture snapshots in the repository"] --> W
    G["GitHub Actions"] -- "OIDC: migrate as portal_owner, then deploy" --> D
    G -- "OIDC: deploy" --> W
    A["Availability tests"] -- "/healthz every 15 minutes" --> W
    A -- "on failure" --> M["Alert email to the owner"]
```
*One web app and one database per environment (test and prod), both in UK West; the app sees only the rows the database allows.*

## Run it locally

Needs Python 3.13 (3.12 or later works) and PostgreSQL 16 or later running locally, for example on macOS:

```bash
brew install python@3.13 postgresql@18 && brew services start postgresql@18
```

Then one command runs the build check and every test suite against a throwaway local database, with no cloud resource:

```bash
./check.sh
```

The first run creates a private Python environment in `.venv` (ignored by git) and installs `requirements-dev.txt` into it; later runs reuse it. Set `PYTHON` to use another environment, or `ADMIN_DATABASE_URL` to point at a PostgreSQL superuser login other than the local socket.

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

Open `http://127.0.0.1:8000`. The footer lists the local test users. Play `client` first: Alex is signed in but "not yet assigned". Switch to `staff`, open Admin, assign Alex to a customer, then switch back to `client`: Alex now sees that customer's pages. The local users only work when `ENV` is `local`; the app refuses to start with them on Azure.

## Monthly running cost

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

A budget alert emails the owner at 50, 80 and 100 percent of £15 a month; the plan is to tear everything down well before the 100 percent mark (`infra/teardown.sh`).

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
| Audit log | In the same database; append-only for the portal's logins; no retention rule | Also copied to a separate write-once store with a set retention |
| Monitoring | Availability tests and an alert email only; no telemetry from inside the app | Application telemetry, log-based alerts and a dashboard |
| Sign-in secret | A one-year client secret per app, kept in Key Vault | A certificate or federated credential instead of a secret |
| Customer writes | None: every customer page only reads | Write paths, each with its own policy and tests |
| Abuse protection | No rate limiting | Rate limits at the platform edge |

## How it was built

Directed by its owner, who set the brief, the acceptance checks and every decision that mattered, and written by AI coding agents working in separate branches. Independent agent reviews tested the safety checks by deliberately breaking the database, and found the most serious defects that way. [`docs/ai-mistakes.md`](docs/ai-mistakes.md) is the honest record of every real defect the agents introduced and how it was caught; [`docs/decisions.md`](docs/decisions.md) records each design decision and its reason.

The checks are built so they cannot pass vacuously:

- each per-table isolation test first proves the other customer has rows in that table;
- the build check is run against 32 deliberately broken versions of the database and must name each defect;
- the list of tables and the list of web routes are read from the live system at test time, so anything new is tested or fails the build;
- connection-reuse tests assert they really ran on the same database process, or fail.

Red build: [a CI run on a branch whose only change drops the orders isolation policy](https://github.com/magrathean-uk/client-portal-slice/actions/runs/45652517011) fails at the build check with `table public.orders: has no portal_app policy reading the customer setting for every command`. The branch is never merged.
