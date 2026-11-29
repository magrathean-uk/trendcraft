# TrendCraft

TrendCraft is a working training portal for corporate clients. People sign in with a Microsoft work account and see the orders, courses, people, reports and training contact of each organisation they are assigned to. Staff assign that access, read the audit log and run the data update from Admin. The [live demonstration](https://trendcraft.hu) uses fictional data for three firms.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/screens/overview-dark.png">
  <img src="docs/img/screens/overview.png" width="100%" alt="Overview page: learners in progress, completions, average attendance and days left, two running programmes with their progress, learners in progress by role and the point of contact.">
</picture>

Each organisation's records are kept apart in the database itself, by PostgreSQL row-level security, so a page can only ever read the organisation its user is working in.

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

1. Open [the client switch](http://127.0.0.1:8000/local/switch/client): the client is signed in but not yet assigned.
2. Open [the staff switch](http://127.0.0.1:8000/local/switch/staff), go to Admin, open the client's account and tick an organisation under Organisation memberships.
3. Open the client switch again to see that organisation's pages.
4. Back on the client's account in Admin, tick a second organisation and save: the client now has the organisation switcher.

The local users work only when `ENV` is `local`, and the app refuses to start with them on Azure. To show a local account photo, name an image per local user before starting, for example `export PORTAL_LOCAL_PHOTOS="client=/path/to/alex.jpg"`. The Dark mode switch is in My account, under Appearance; the public help page is `/faq`.

The same access can be given from the command line. `grant-access` adds memberships (customer references as in `demo_data/crm_snapshot_1.json`; the first listed is where the person lands), and `mark-contractor` labels the person a contractor, which grants nothing (`unmark-contractor` clears it):

```bash
PORTAL_ACCESS_TENANT_ID=11111111-1111-4111-8111-111111111111 \
PORTAL_ACCESS_OBJECT_ID=33333333-3333-4333-8333-333333333333 \
PORTAL_ACCESS_CUSTOMERS=AC-EX7R9X,AC-9MQMC7 \
  .venv/bin/python -m app.cli grant-access
```

## Checks

`./check.sh` is the only gate: a push to `main` starts nothing. Against a throwaway local database and with no cloud resource it runs the JavaScript type check, the build check, the design lint, the infrastructure dry runs, every test suite and then the browser suite in Chromium, WebKit and Firefox (`--quick` skips the browser suite). Set `PYTHON` to use another environment, or `ADMIN_DATABASE_URL` to use a PostgreSQL superuser login other than the local socket. The checks give `portal_app` and `portal_owner` new random passwords on whichever server that reaches, so a local demo on the same server needs its `bootstrap` line run again afterwards (no data is lost).

## Deploy

Run `./check.sh` on the intended commit from a clean `main` checkout. Then run `PORTAL_PREFIX=<prefix> infra/deploy.sh --checked-commit "$(git rev-parse HEAD)" prod`. The command applies and validates migrations, confirms sign-in is required, uploads the pinned commit and verifies the running version. See the [infrastructure guide](infra/README.md) for setup, schema changes, recovery and rollback.

## More

- [`infra/README.md`](infra/README.md): building, releasing and removing the Azure environment.
- [`DESIGN.md`](DESIGN.md): the design system.
- [`LICENSE`](LICENSE) (MIT) and [`THIRD-PARTY-NOTICES.md`](THIRD-PARTY-NOTICES.md): the licence and the third-party notices.
