# Infrastructure

Scripts for Azure (UK West): the two real environments (`test` and `prod`), their health alerting, the budget and the hand deployment. A one-day sign-in trial on 25 November 2026 used an earlier script that has since been removed; its results are kept below. Test and prod were built with these scripts. Every script that changes Azure or Entra is also dry-run tested by `./check.sh`, which fails if a dry run calls `az`, `gh` or `curl`.

There is no pipeline. GitHub Actions was retired on 27 November 2026 at the owner's instruction: a push to `main` starts nothing, `./check.sh` is the only gate, and deployments are run by hand from the Mac with `deploy.sh`, test first and then prod (prod alone, with `--checked-commit`, where no test site is kept).

Every script that changes Azure or Entra takes `--dry-run`, which prints the commands and runs nothing: it makes no `az`, `gh` or network call at all (`teardown.sh` and `demo-accounts-cleanup.sh` are dry runs unless you pass `--yes`). `build-zip.sh`, `azure_bootstrap.py` and `redact_principal.py` change nothing in the cloud and have no dry run. None prints an account, tenant or subscription ID or a secret: error text has anything ID-shaped replaced, and in a real run also connection strings, host names, IP addresses and every resource name built from the prefix (`redact` in `lib.sh`); the commands that handle a secret or this Mac's address print only fixed failure messages; and secrets travel only in private temporary files (passed to `az` as `@file`) or in a program's environment, never on a command line, where other programs on the machine could read them (`./check.sh` fails if a script passes `--admin-password` a value or reads `sys.argv`).

| File | What it is |
|---|---|
| `authsettings.json` | The `authsettingsV2` body, with placeholders for issuer, client ID and the secret's setting name |
| `app-registration.sh` | Creates or updates an Entra app registration, grants admin consent, stores the client secret (app setting, or Key Vault with `--key-vault`); run by `sign-in.sh` |
| `environments.sh` | The real environments: resource group, plan, Key Vault, two web apps, two PostgreSQL servers, firewall rules, database bootstrap, Key Vault references |
| `azure_bootstrap.py` | Creates the three database roles and the database on Azure's PostgreSQL, whose admin is not a superuser (run by `environments.sh`) |
| `sign-in.sh` | Entra app registration and `authsettingsV2` for test and prod |
| `monitoring.sh` and `monitoring.json` | Application Insights, availability tests, action group, alert rules, and the £15 budget |
| `database-command.sh` | Runs `migrate`, `reset` or `grant-staff` on test or prod from the Mac, through a temporary firewall rule |
| `deploy.sh` | Deploys the commit at `HEAD` of a clean `main` to test or prod from the Mac: migrate and build check, sign-in check, clean zip upload, build-off check, smoke test that the running code is this commit (see "Deploying"); `--stop-app` stops the web app across a schema change the running code cannot live with (see "Deploying a schema change") |
| `build-zip.sh` | Builds the zip `deploy.sh` uploads: the files of the pinned commit (or, run alone, HEAD), the Linux packages from its `requirements.txt`, and `build-commit.txt` holding the full commit |
| `demo-accounts-cleanup.sh` | Revokes the two demo accounts' sign-in sessions and deletes them; tokens already issued can work for up to an hour. Dry run unless `--yes` |
| `teardown.sh` | With `--environments`: deletes the real resource group, purges its Key Vault name, removes the custom role and deletes the budget. GitHub's environments and the sign-in registrations stay. Dry run unless `--yes` |
| `redact_principal.py` | Turns a real sign-in header into a test fixture: swaps IDs, names, emails and other values for invented ones, but keeps claim types, dates, the sign-in method and any text around an ID. Read its output before committing |
| `lib.sh` | Shared helpers (dry-run, ID hiding, names, passwords); not run on its own |

Needs on the Mac: `az` (signed in as a Global Administrator of the home tenant and Owner of the subscription), `jq`, `git`, `curl`, `zip`, and the project's Python with `requirements.txt` installed (set `PYTHON` to it; `deploy.sh` defaults to `.venv/bin/python`, which `./check.sh` makes).

Custom hostnames bound to an app are included in its Microsoft sign-in registration. DNS and TLS are managed separately.

For test and prod, `sign-in.sh --dry-run <prefix>` previews registration changes; run without `--dry-run` to apply them. Registrations use stable portal tags and adopt uniquely matching old names. `PORTAL_PUBLISHER_DOMAIN`, when set, is checked against the current value; Microsoft requires changes in the Entra admin center.

Re-running `sign-in.sh` keeps the client secret and registers callbacks for the web app’s current bound hostnames, including its custom hostname. `app-registration.sh --rotate-secret` adds a new one-year secret and points the setting at it; the old secret stays valid until it expires or is removed by hand. With `--key-vault` (as `sign-in.sh` uses it), a re-run keeps the setting only if it is exactly the Key Vault reference to that vault's secret and the secret exists; anything else, such as a plain secret, stops the script. A new registration is created with its tag in the same Graph call, so a run interrupted straight after cannot leave an untagged copy for the next run to duplicate. A dry run cannot look anything up, so it always prints the "create" path.

### Owner access

The ordinary `sign-in.sh` run requires platform authentication on protected paths. To enable the independent owner sign-in, first deploy a commit that enforces its own authentication on every protected route. Configure `PORTAL_OWNER_AUTH` on that app as the Key Vault reference to `<env>-owner-auth`, grant the app identity access to that one secret, and check the reference resolves. Then run `infra/sign-in.sh --only test --owner-access <prefix>` and check the landing page, Microsoft sign-in and the owner sign-in on test before applying the same steps to prod.

With `--owner-access`, the script refuses to change any selected app until the exact expected owner reference reads `Resolved`. It keeps App Service authentication and the Microsoft provider enabled, and sets the platform to let anonymous requests reach the app. It removes `/` from the platform's excluded paths so a Microsoft session reaches the app on the home page. The app refuses access to its protected routes unless a valid owner session or Microsoft identity is present. Running without `--owner-access` returns the platform to its default required-authentication mode.

Deployment checks require an unauthenticated request to `/orders` to receive either the platform's Microsoft redirect or the app's 401 with `X-Portal-Authentication: sign-in-required`. For the latter they also verify App Service authentication is enabled, the Microsoft provider is enabled, and the expected owner secret reference resolves. For an already stopped app, use the recovery procedure under [Deploying a schema change](#deploying-a-schema-change).

## The sign-in trial (history)

On 25 November 2026 a one-day trial app, with its own resource group, plan, web app and registration, checked how App Service sign-in behaves before the real environments were built. It ran a bare identity page and a route that handed the signed-in person their own raw header, so a test fixture could be made. The script that built it and that code were removed once the trial was over; the results below are what it proved. The header was turned into `tests/fixtures/principal_captured.json` with `pbpaste | python3 infra/redact_principal.py`.

## Sign-in trial results (25 November 2026, UK West)

Verified by the lead without signing in:
- The requested scope at `/.auth/login/aad` is exactly `openid+profile+email`.
- `/healthz` and `/healthz/` return 200 without sign-in; the app serves both.
- Every excluded path reaches the app without sign-in, and the trailing wildcard works: `/static/app.css` is let through while `/staticx` and `/privacy/x` are stopped.
- A browser (any `Mozilla/...` user agent) is redirected to Microsoft sign-in with 302; any other client gets 401. Smoke tests and checks therefore send a browser user agent.
- `login_hint` is passed on and pre-fills the username box on Microsoft's sign-in page. QR code format: `https://HOST/.auth/login/aad?login_hint=<url-encoded user name>`. The passcode is still typed.
- The sign-in settings took effect only after an app restart; `sign-in.sh` restarts the app after applying them.
- The first start after the server-side build exceeded the deployment's 10-minute wait, and the app came up two minutes later on its own. A failed `az webapp deploy` is not proof the app is down: check `/healthz`. Deployments no longer build on the server for this reason (see "Deploying").

Checked by the owner signing in (26 November 2026):
- A home-tenant account signs straight in with no consent or extra-information screen, and the app parses the identity.
- The real sign-in header was captured, redacted with `redact_principal.py` and kept as `tests/fixtures/principal_captured.json`; the identity tests run against it.
- The trial app and its app registration were then deleted, and its code removed from the repository.

Moved to the deployed environments: demo accounts with a Temporary Access Pass sign in on test and prod. Not verified: other-tenant behaviour of the `organizations` issuer (needs a second tenant).

---

# Building test and prod

`<prefix>` is the same short name for everything below (3 to 15 characters). Use a neutral one: every resource name is built from it and `deploy.sh` reads it from `PORTAL_PREFIX` in your shell, but the web addresses it makes (`<prefix>-test.azurewebsites.net`, `<prefix>-prod.azurewebsites.net`) are public.

## Run order

Dry-run each script first and read it; every one prints the exact commands.

1. **Check the tools.** `az login` is done, you are Owner of the subscription, and `PYTHON` points at the project's venv Python.
2. **Environments** (about 15 to 20 minutes; the database servers are the slow part):
   `infra/environments.sh --dry-run <prefix>`, then
   `export PORTAL_ALLOWED_TENANTS="<tenant id>,<tenant id>"` (your own shell, never a file or a deployment) and
   `PYTHON=<venv python> infra/environments.sh <prefix>`.
3. **Sign-in** (use the issuer the sign-in trial proved, `organizations`):
   `infra/sign-in.sh --dry-run <prefix>`, then `infra/sign-in.sh [--issuer common] <prefix>`.
4. **Monitoring and budget:**
   `export PORTAL_ALERT_EMAIL="<an address>"` (the action group and budget need one; see the action group row below for delivery) then `infra/monitoring.sh --dry-run <prefix>` and `infra/monitoring.sh <prefix>`.
5. **First seed** (the apps need the tables and the demo data before `/healthz` can say ok):
   `PYTHON=<venv python> infra/database-command.sh <prefix> test migrate`, then `... test reset`, and the same two for `prod`.
   The first `prod migrate` here is the one agreed bootstrap step outside `deploy.sh`: an empty database has to get its schema before the smoke test can pass. `database-command.sh` refuses `prod migrate` once prod has any applied migration; every later prod migration goes through `deploy.sh prod`, which runs only once test passes the full smoke check on the same commit. (`reset` and `grant-staff` stay available by hand.)
6. **Name the staff user** (your own account):
   `PORTAL_STAFF_TENANT_ID=<tenant id> PORTAL_STAFF_OBJECT_ID=<object id> PYTHON=<venv python> infra/database-command.sh <prefix> prod grant-staff` (and `test` if you want staff there too).
7. **First deployment:** on a clean `main`, `./check.sh`, then `PORTAL_PREFIX=<prefix> infra/deploy.sh test`, then `PORTAL_PREFIX=<prefix> infra/deploy.sh prod`. Where no test site is kept, skip `test` and use the production-only form under "Deploying".
8. **Check** both apps: the requested scope at `/.auth/login/aad` is exactly `openid profile email https://graph.microsoft.com/User.Read`; `/healthz` and `/healthz/` answer 200 without sign-in, and `/` shows the public landing page. With a browser user agent (`curl -A 'Mozilla/5.0'`), `/orders` redirects to Microsoft in platform-enforced mode or returns the verified sign-in-required 401 in owner-access mode. Application Insights shows the availability tests reporting after the first deploy.

Running any script a second time is safe. If a step stops half way, fix the cause and run the same command again. That includes `demo-accounts-cleanup.sh`: an account an earlier run already deleted counts as done.

Rehearsing the failure alert (acceptance check 7): on the test app, point `DATABASE_URL` at a database that does not exist (`az webapp config appsettings set` with a plain value), check `/healthz` returns 503, wait for the alert to show as fired under the test app's alerts in the Azure portal (about five minutes in the two rehearsals on 26 November 2026), then put the Key Vault reference back by running `infra/environments.sh --only test <prefix>` (a re-run waits until the reference reads Resolved). Never stop a database server for this.

## What each script creates (test and prod)

All in one resource group `<prefix>-rg`, UK West, tagged `purpose=portal`.

| Thing | Made by | Details |
|---|---|---|
| Resource providers `Microsoft.Web`, `DBforPostgreSQL`, `AlertsManagement`, `KeyVault`, `Insights`, `OperationalInsights`, `ManagedIdentity`, `Consumption` | `environments.sh`, `monitoring.sh` | Registered only if not already; free |
| App Service plan `<prefix>-plan`, Linux B1 | `environments.sh` | One plan, both apps |
| Web apps `<prefix>-test`, `<prefix>-prod` | `environments.sh` | Python 3.13, Always On, https only, FTP off, TLS 1.2, system-assigned identity (used only to read Key Vault), startup command as in the experiment, `SCM_DO_BUILD_DURING_DEPLOYMENT=false`, `ENABLE_ORYX_BUILD=false`, `PYTHONPATH`, `WEBSITES_PORT=8000`, `ENV`, `APP_VERSION=initial` on a new app only (nothing on Azure uses it any more: `/healthz` reports the zip's `build-commit.txt`, and `deploy.sh` no longer sets it), `PORTAL_ALLOWED_TENANTS` from your shell if exported. `PORTAL_EXPERIMENT` is never set |
| PostgreSQL servers `<prefix>-test-pg`, `<prefix>-prod-pg` | `environments.sh` | Flexible Server, Burstable B1ms, newest major version offered in UK West (found at run time; 18 on 25 November 2026), 32 GiB (the smallest), no autogrow, 7 days backup, public access, "allow Azure services" off |
| Database firewall rules `webapp-<ip>` | `environments.sh` | One per address in that app's `possibleOutboundIpAddresses`; stale ones are removed on re-run. Re-run the script if the plan is ever scaled out. A re-run also stops on any rule starting at `0.0.0.0` (what "allow Azure services" makes) and lists, without deleting, any rule these scripts did not make |
| Roles `portal_owner`, `portal_app`, `portal_ops` and database `portal` | `azure_bootstrap.py` | See the next section |
| Key Vault `<prefix>-kv` | `environments.sh` | RBAC mode, soft delete 7 days. Holds `<env>-admin-url`, `<env>-owner-url`, `<env>-app-url` (the connection strings, random 32-character passwords made once, never printed) and, from `sign-in.sh`, `<env>-signin-client-secret` |
| Key Vault reference `DATABASE_URL` on each app | `environments.sh` | Points at that app's `<env>-app-url` (the `portal_app` login). The app's identity has "Key Vault Secrets User" on that one secret, and `sign-in.sh` gives it the same role on its own `<env>-signin-client-secret`: two secrets, never the vault, so it cannot read the owner or admin strings |
| Entra registration and `authsettingsV2`, one per app | `sign-in.sh` | Named "Client Portal" (prod) or "Client Portal (Test)" (test) and found again on later runs by a tag built from `<prefix>-<env>`; the script adopts an older registration named `<prefix>-<env>-signin` if exactly one exists. Microsoft provider, `organizations` issuer, token store on, login parameters `response_type=code id_token` and `scope=openid profile email https://graph.microsoft.com/User.Read` (for the account photo), redirect to sign-in except `/`, `/healthz`, `/healthz/`, `/privacy`, `/how-it-works`, `/signed-out`, `/favicon.ico` and `/static/*` |
| Log Analytics workspace, Application Insights (workspace-based), action group, two Standard availability tests, two alert rules | `monitoring.sh` (one ARM template) | No SDK telemetry. Tests: `GET /healthz`, every 15 minutes, five locations (UK South, UK West, North Europe, West Europe, France Central), redirects not followed, 200 and `"status":"ok"` required, retries on. Each alert rule fires when the test fails from one or more locations (evaluated every minute over five minutes) and resolves when the test passes again; it shows as fired in the Azure portal and calls the action group. The action group holds one email address (`PORTAL_ALERT_EMAIL`), but that mail is not delivered in this demo: Microsoft does not deliver its service mail to a domain registered in an unlicensed tenant. Production would route the action group to the on-call channel |
| Budget `<prefix>-portal-budget` | `monitoring.sh` | £15 a month in the subscription's billing currency, with thresholds at 50, 80 and 100 percent of actual spend. It covers the whole subscription, not only this resource group. Its notifications go to the same address as the alerts and are not delivered in this demo (see the action group row) |
| Managed identities `<prefix>-test-deploy`, `<prefix>-prod-deploy`, custom role `<prefix> portal database firewall`, GitHub environments `test` and `prod` with their secrets, repository variable `DEPLOY_ENABLED` | the retired GitHub setup script (retired 27 November 2026) | Made for the hosted deployment and no longer used by anything; left in place until removed by hand. `teardown.sh` still removes the identities (with the group) and the custom role |

Passwords: the three database logins per environment are generated on the Mac the first time and kept in the Key Vault. The owner string (`<env>-owner-url`) is read from the vault on your Mac by `deploy.sh` and `database-command.sh`, at run time, and never printed. The admin and owner strings never reach an app. You (the person who ran the scripts) hold "Key Vault Secrets Officer" on the vault so later runs can read them back.

## Database bootstrap on Azure

Azure's PostgreSQL Flexible Server does not give you a superuser. The admin login you choose at creation is a member of Microsoft's `azure_pg_admin` group and holds `LOGIN`, `NOSUPERUSER`, `INHERIT`, `CREATEDB` and `CREATEROLE`; only Microsoft holds superuser ([Manage users](https://learn.microsoft.com/en-us/azure/postgresql/flexible-server/how-to-create-users), [Access management](https://learn.microsoft.com/en-us/azure/postgresql/security/security-access-control)). On PostgreSQL 16 and later a `CREATEROLE` user may only grant roles it has `ADMIN OPTION` on, may not change attributes it does not itself hold, and receives only `ADMIN OPTION` (no `SET`, no `INHERIT`) on the roles it creates ([PostgreSQL 16 notes](https://www.postgresql.org/docs/16/release-16.html), [GRANT](https://www.postgresql.org/docs/16/sql-grant.html)). Azure also keeps the `public` schema owned by `azure_pg_admin` on every version, not by `pg_database_owner`.

The statements, run as the admin by `azure_bootstrap.py` (the same end state as `python -m app.cli bootstrap`):

```sql
-- in the "postgres" database
CREATE ROLE portal_owner LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION PASSWORD '...';
CREATE ROLE portal_app   LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION PASSWORD '...';
CREATE ROLE portal_ops   NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION;
GRANT portal_ops   TO portal_app   WITH INHERIT FALSE, SET TRUE;
GRANT portal_ops   TO portal_owner WITH INHERIT FALSE, SET TRUE;
GRANT portal_owner TO <the admin>  WITH INHERIT FALSE, SET TRUE;   -- so the admin may hand the database over (taken back below)
CREATE DATABASE portal;                                              -- owned by the admin for now
REVOKE ALL ON DATABASE portal FROM PUBLIC;
GRANT CONNECT ON DATABASE portal TO portal_app;
-- connected to "portal":
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE, CREATE ON SCHEMA public TO portal_owner;
-- back in "postgres":
ALTER DATABASE portal OWNER TO portal_owner;                         -- after this the admin cannot connect to portal
REVOKE portal_owner FROM <the admin>;                                -- the hand-over grant goes again (every run)
```

After the hand-over the admin keeps only what PostgreSQL gives the creator of a role: `ADMIN OPTION` on `portal_owner`, with no `SET` and no `INHERIT`. That still lets the admin grant itself `SET` again or reset `portal_owner`'s password, so it is not a security boundary against the admin; it only means the admin holds no standing right to act as `portal_owner`.

**Can `app/cli.py bootstrap` do it unchanged? No.** I reproduced it on PostgreSQL 18 with a non-superuser admin that has only `CREATEDB` and `CREATEROLE` and owns the `public` schema through an `azure_pg_admin`-like group (PostgreSQL 18 and 16 behave the same here). Three things stop it:

1. `CREATE DATABASE ... OWNER portal_owner` fails with `must be able to SET ROLE "portal_owner"`: the admin created the role but holds only `ADMIN OPTION` on it. Fix: the extra `GRANT portal_owner TO <admin> WITH INHERIT FALSE, SET TRUE`.
2. Running bootstrap a second time fails in `ALTER ROLE ... NOSUPERUSER ...` with `Only roles with the SUPERUSER attribute may change the SUPERUSER attribute`; `CREATE ROLE` accepts those words, `ALTER ROLE` does not for a non-superuser. Fix: on an existing role set only `LOGIN`/`NOLOGIN` and the password, then check the five attributes in `pg_roles` and stop if any is wrong.
3. The order of the database steps matters: after `REVOKE ALL ON DATABASE ... FROM PUBLIC` and the owner change, the admin can no longer connect to `portal` (its `CONNECT` came from `PUBLIC`), so the schema work must come first; and because the `public` schema belongs to the admin group on Azure, `portal_owner` needs an explicit `GRANT USAGE, CREATE ON SCHEMA public` or its first migration fails.

`azure_bootstrap.py` does it in the right order and is safe to run twice. On the throwaway local cluster that mimics Azure it was followed by `migrate`, `reset` and `checks.build_check`, all green. `app/cli.py` does not need to change for Thursday; the local path (`./check.sh`) keeps using it as it is. If you would rather have one command for both, `bootstrap()` needs those three changes and `azure_bootstrap.py` can then be deleted.

## Deploying

Run `./check.sh` first and deploy only a commit it passed: `deploy.sh` does not run the suite (it takes about seven minutes), but it refuses a checkout with uncommitted or untracked changes and any branch other than `main`, so what is uploaded is exactly the commit it reports.

```sh
./check.sh
PORTAL_PREFIX=<prefix> infra/deploy.sh --dry-run test   # optional: prints the steps, contacts nothing
PORTAL_PREFIX=<prefix> infra/deploy.sh test
PORTAL_PREFIX=<prefix> infra/deploy.sh prod
```

**Production-only installations.** Where no test site is kept, deploy prod alone: `PORTAL_PREFIX=<prefix> infra/deploy.sh --checked-commit <full 40-character SHA> prod`. The option states that you ran the whole `./check.sh` and it passed on exactly that commit, and it replaces the test-site gate; the test site is not queried at all. The value must be the full lower-case SHA of the commit pinned at the start (an abbreviation, another commit or any other environment is refused before any Azure call). The same option goes on `--stop-app` and `--recover-stopped` runs (see "Deploying a schema change"). Everything else is unchanged: clean `main`, the `git archive` export, migration and build check, the sign-in check, `--clean true`, the build-off check, the deployed-commit and sign-in smoke test, firewall cleanup and the lock. Without the option, `prod` keeps its test gate.

Needs `az` signed in with rights on the resource group (the web app, the database firewall and the Key Vault secret `<env>-owner-url`; the subscription owner who built the environments has them), `PORTAL_PREFIX` in your shell, and `PYTHON` (default `.venv/bin/python`). The first line it prints says `./check.sh` must have passed on this commit; the script does not run it. It pins the full commit once at the start and exports that commit's files with `git archive` into a temporary folder; the migration, the build check and the zip are all made from that folder and `build-commit.txt` in the zip names that commit, so a `main` that moves while the script waits cannot change what is shipped. `prod` refuses to start unless the test site passes the same smoke check the deployment ends with (status ok, a numeric `sync_age_s`, this commit's version, and `/orders` requiring sign-in). A dry run works in any checkout and says what a real run would refuse; a real run needs a clean `main`. A lock in the clone's `.git` folder stops a second deployment while one is running.

For the environment named, in this order:

1. **migrate:** finds this Mac's address, adds a temporary firewall rule `deploy-from-this-machine` for it, reads the owner connection string from the vault, waits for the rule to take effect, runs `python -m app.cli migrate` as `portal_owner`, then `python -m checks.build_check` against that same migrated database while the rule is still open, and removes the rule. The rule is removed however the script ends (the deployment lock is held until that cleanup finishes), including a failed step or Ctrl-C: the removal lists and deletes for about two and a half minutes until a listing shows the rule gone (after an interrupted create, until three listings in a row do), and if it still cannot confirm that, the last line printed says a rule may be open on that environment's database, with the command to close it. `database-command.sh` and `environments.sh` behave the same.
2. **deploy:** first checks that `/orders` requires sign-in. A site that cannot answer uses the platform-authentication check described under Owner access. The script then builds the zip with `infra/build-zip.sh` from the exported files (the pinned commit, the packages and `build-commit.txt`, see below), uploads it with `az webapp deploy --type zip --clean true --restart true` (the web root is emptied first, so it holds exactly the zip), checks that `SCM_DO_BUILD_DURING_DEPLOYMENT` and `ENABLE_ORYX_BUILD` both read false, then smoke tests: it polls `/healthz` for up to ten minutes until it reports the commit's first seven characters, and the answer must also have `status` ok and a numeric `sync_age_s`; `/orders` must still require sign-in.

### Deploying a schema change

The default path above migrates while the old code is still serving and then uploads the new code, so for a minute or two the old code runs on the new schema. That is fine when the old code can live with the change (a new column with a default, a new table). When it cannot, stop the app across the change:

```sh
./check.sh
PORTAL_PREFIX=<prefix> infra/deploy.sh --dry-run --stop-app test   # shows the stop and the start in their places
PORTAL_PREFIX=<prefix> infra/deploy.sh --stop-app test
PORTAL_PREFIX=<prefix> infra/deploy.sh --stop-app prod
```

The `test` lines above apply only where a test site is kept. On a production-only installation, skip them and run `./check.sh` on the release commit at `HEAD` of a clean `main`; `<SHA>` is that commit's full 40-character SHA (`git rev-parse HEAD`), and each release, recovery or revert deployment needs its own:

```sh
PORTAL_PREFIX=<prefix> infra/deploy.sh --dry-run --stop-app --checked-commit <SHA> prod
PORTAL_PREFIX=<prefix> infra/deploy.sh --stop-app --checked-commit <SHA> prod
```

Use `--stop-app` for an incompatible change on a running app. It checks sign-in, stops the app, migrates and build-checks, verifies server builds are off, uploads without restart, starts and smoke tests. The upload uses `--track-status false` and retries up to three times. If stopping fails before migration starts, the script attempts to restart the previously running app. If migration fails, the script restarts the previously running app only when successful ledger reads before and after the attempt match. If a read fails or the ledger changed, it leaves the app stopped: each migration is transactional, but earlier migrations may already have committed. Failures after a successful migration also leave it stopped. A failed start or smoke test triggers another stop; if that cannot be confirmed, stop the app manually.

To recover, fix the reported problem, keep the app stopped and run `PORTAL_PREFIX=<prefix> infra/deploy.sh --recover-stopped <env>` on the checked release. The script verifies the stopped state and either platform-enforced sign-in or owner-mode platform configuration and the resolved Key Vault secret reference before migrating and uploading. It does not trust an authentication marker from the stopped app. It then starts only after a successful clean upload and checks the running commit and protected page; a failure stops it again. Applied migrations are skipped. Test must pass on the same commit before prod recovery; on a production-only installation run the full `./check.sh` on that exact commit and add `--checked-commit <SHA>` (its full SHA) instead: `PORTAL_PREFIX=<prefix> infra/deploy.sh --recover-stopped --checked-commit <SHA> prod`. If the schema itself cannot be repaired forward, use the rollback procedure below.

Every migration from `0003` on takes its locks first, in the order a live request takes them (`app_users`, then `membership`, then `audit`), with a five-second `lock_timeout`, so even on the default path it cannot deadlock with a request; the failing migration rolls back on "lock timeout"; earlier migrations in the same run may already have committed.

**Rolling back a schema change** runs in the matching order, with the app stopped across it: the rollback first, then the older code.

1. Revert the application's schema and code changes on `main`, keeping the deployment tooling that provides `--recover-stopped`. Run the full `./check.sh` on the revert commit.
2. `az webapp stop --resource-group <resource group> --name <app>`.
3. Run the rollback SQL kept with that release's records as `portal_owner` (`psql -v ON_ERROR_STOP=1 -f`, through a temporary firewall rule for this Mac, as `database-command.sh` opens one), one transaction per migration, newest first. It takes the same locks with the same five-second bound.
4. `PORTAL_PREFIX=<prefix> infra/deploy.sh --recover-stopped <env>`: it finds nothing to migrate, uploads the older code and starts the app. On a production-only installation this is `PORTAL_PREFIX=<prefix> infra/deploy.sh --recover-stopped --checked-commit <SHA> prod`, where `<SHA>` is the full SHA of the revert commit that `./check.sh` just passed.

Test first, then prod, as for any deployment; a production-only installation deploys prod alone with `--checked-commit`.

**How a deployment proves which code runs.** The version `/healthz` reports is read by the running app, once at start, from `build-commit.txt` in its own files (`app/main.py`, `BUILD_COMMIT`); `APP_VERSION` is used only when that file is missing, which is the case for local runs and tests, and a damaged file reports `unknown`. Nothing the script sets can therefore make the smoke test pass: only a process started from the uploaded zip reports the new commit. Until 28 November 2026 the version came from the `APP_VERSION` setting the script itself wrote, so the check compared the script's value with itself, and test passed while running code built on 25 November: an `oryx-manifest.toml` and `output.tar.zst` left in the web root by an old server-side build made App Service unpack and run that archive instead of the uploaded files. The upload alone also never removed files deleted from the repository.

The script cannot look for or remove `oryx-manifest.toml` itself: the installed `az` (2.90) has no documented command that lists or deletes one file in a Linux web app's web root; Kudu's file API and SSH do, but need the site's host and a credential, which the script does not handle or print. It relies on three things instead: `--clean true` removes everything not in the zip, the manifest included; the build-off check stops the deployment, naming the file, if a server-side build is switched on (it would write a new manifest on every upload); and the version proof fails loudly, naming `oryx-manifest.toml` and `output.tar.zst` and where to remove them, if the site still reports another commit after ten minutes. `APP_VERSION` is no longer set and can be deleted from both apps; it does no harm while it stays.

It ends with one line naming the commit now live and the environment. No step prints an account, tenant, subscription, address or connection string: the owner string stays in the environment of the migrate and build-check commands only, error text has anything ID-shaped replaced, and `az` runs with errors only. `PORTAL_ALLOWED_TENANTS` is never set by a deployment, and the app never receives the owner password.

**The build happens on the Mac, not on Azure.** `infra/build-zip.sh` installs `requirements.txt` for 64-bit Linux and Python 3.13 (wheels only, so nothing is compiled) into `.python_packages/lib/site-packages`, and zips that folder and `build-commit.txt` (the full commit, written only into the zip and ignored by git) next to the committed files. The app settings switch the server-side build off (`SCM_DO_BUILD_DURING_DEPLOYMENT=false`, `ENABLE_ORYX_BUILD=false`), `PYTHONPATH` points at the shipped folder, and the start command is `python -m gunicorn`, so the shipped gunicorn and `uvicorn-worker` are used instead of the copy in the App Service image. The server-side build took about four minutes on B1, which made `az webapp deploy` fail with HTTP 502 and then 504 (gateway timeout) while the app was in fact coming up. The zip is about 15 MB. To build the zip by hand from HEAD: `infra/build-zip.sh /some/folder/site.zip`; `deploy.sh` passes the exported folder as a second argument and its commit in `BUILD_COMMIT_SHA`.

### Settings to change on the apps that already exist

`environments.sh` writes these on a new app and on a re-run, but the two live apps were made with the old build-on-the-server settings. Change them once, with your own prefix. Nothing here is secret.

```sh
PREFIX=<prefix>
START='python -m gunicorn --worker-class uvicorn_worker.UvicornWorker --workers 1 --bind 0.0.0.0:8000 --forwarded-allow-ips='"'"'*'"'"' --timeout 120 app.main:app'
for ENV in test prod; do
  az webapp config appsettings set --resource-group "$PREFIX-rg" --name "$PREFIX-$ENV" --output none --settings \
    SCM_DO_BUILD_DURING_DEPLOYMENT=false ENABLE_ORYX_BUILD=false \
    PYTHONPATH=/home/site/wwwroot/.python_packages/lib/site-packages
  az webapp config set --resource-group "$PREFIX-rg" --name "$PREFIX-$ENV" --startup-file "$START" --output none
done
```

(`WEBSITES_PORT=8000` stays as it is. The new start command is the same as the old one with `python -m` in front.) Or run `infra/environments.sh <prefix>` again (it is safe to run twice), which sets the same values.

Order matters once: until the first deploy with the new zip, the running app has no shipped packages, so it will not start after these settings take effect. Make the change, then run `deploy.sh` straight away. The test app is down for those few minutes; do prod only after test has passed its smoke test.

## Cost of the two environments

From Microsoft's public retail price list (`https://prices.azure.com/api/retail/prices`, region `uksouth`, GBP), read on 25 November 2026. One month is 730 hours. No VAT.

| Resource | List price | Per month | Thu evening to Tue (about 120 hours) |
|---|---|---|---|
| App Service plan, Linux B1 (both apps) | 1.35p per hour | £9.86 | £1.62 |
| PostgreSQL Flexible Server compute, Burstable B1ms, two servers | 1.43p per hour each | £20.88 | £3.43 |
| PostgreSQL storage, 32 GiB each, two servers | 10p per GB per month | £6.40 | £1.05 |
| PostgreSQL backup storage | 7.52p per GB per month beyond the free allowance (equal to the provisioned storage) | nil at this size | nil |
| Standard availability tests, 2 tests, 5 locations, every 15 minutes (29,200 runs) | 0.05p per run | £14.60 | £2.40 |
| Key Vault, a handful of reads | 2.26p per 10,000 operations | under £0.01 | nil |
| Application Insights and Log Analytics, availability results only (about 30 MB) | first 5 GB a month free | nil | nil |
| Action group email, alert rules, budget, managed identities, Entra registrations | no charge at this scale | nil | nil |
| **Total** | | **about £51.73** | **about £8.50** |

The availability tests are the largest item you control: each test costs £7.30 a month at five locations every 15 minutes. Three locations would save about £5.84 a month; the brief asked for five. With the £15 budget the 100 percent threshold is crossed around day nine if everything is left running, so tear down on Tuesday (below). Retries add runs only while a test is failing.

## Teardown and the demo accounts

- `infra/teardown.sh --environments <prefix>` shows the plan; add `--yes` to delete the real group, purge the Key Vault name, remove the custom role and delete the budget. It needs `--environments`. GitHub's environments and secrets from the retired hosted deployment are left, and so are the two sign-in registrations; delete them by hand if you want them gone.
- `infra/demo-accounts-cleanup.sh <upn-1> <upn-2>` shows the plan; add `--yes` to revoke both accounts' sessions and delete them. It insists on exactly two names and refuses the account you are signed in as. An account that is already gone counts as done, so a run that stopped between the two can be run again; it says so for each such name, so check it is not a typo. Tokens already issued can work for up to an hour.

## Environments: what the live run showed, and what is still open

Shown on the live environments (25 and 26 November 2026): the monitoring template deployed; the hosted deployment's migration jobs (retired 27 November 2026) reached both databases through the custom firewall role and ran the build check there; `azure_bootstrap.py` ran on both servers; deploys answered `/healthz` with their own version; and the availability alert fired on test within about five minutes of a broken database setting and resolved after it was put back, twice.

Still open:
- Sign-in from a second organisation's tenant with the `organizations` issuer is untested (no second tenant).
- Alert and budget notifications are not delivered (see the action group row above).
- Key Vault references: a role assignment can take minutes to work, and App Service fetches a secret again only when the app's settings change. `environments.sh` (for `DATABASE_URL`) and `sign-in.sh` (for the sign-in secret) wait up to three minutes, writing the same reference again between checks, and stop with an error if it never reads Resolved.
- Managed identity from the app to the database is the production target and is not built; the app uses a password from Key Vault (listed in the main README).

## Microsoft account photos

The account slot shows the signed-in person's own Microsoft profile photo, or their initial when there is none.
**The portal never sends the Graph token to the browser, and a session can only ever get its own photo:** `GET /me/photo`
takes no parameter, so the session alone decides whose photo comes back. App Service's own `/.auth/me` endpoint can
return the token to the same signed-in person; it carries `User.Read` only, which reads that person's own profile, so
it gives them nothing they could not already see.

### How it works

- App Service authentication asks Microsoft for one extra delegated permission at sign-in, `User.Read`, and keeps the
  resulting Graph access token in its token store. On every request it forwards, the platform adds that token as the
  `X-MS-TOKEN-AAD-ACCESS-TOKEN` header (with `X-MS-TOKEN-AAD-EXPIRES-ON`).
- Pages ask for `/me/photo` only when that header is present (`user.profile_photo_enabled`, set in `render_page`).
- `GET /me/photo` (`app/photo.py`) checks the sign-in exactly like every other page, then calls
  `https://graph.microsoft.com/v1.0/me/photos/96x96/$value` with the token: a fixed host and path, a 3-second timeout,
  no redirects followed. It returns the bytes only if they are a JPEG or PNG of at most 256 KB whose first bytes agree
  with Graph's declared type, with the portal's own fixed `Content-Type`, `Cache-Control: private, no-store` and
  `X-Content-Type-Options: nosniff`. Nothing else from Graph is passed on.
- Every miss (no photo, no token, an expired token, a Graph error, a timeout, a redirect, too big, not an image) is an
  empty 404 and the slot keeps the initial. A miss writes nothing to the database; the log gets a fixed reason and,
  for a Graph error, its status code only.
- No cache: each page view asks Graph once, so two accounts on one browser each see their own photo or initial.
- Locally there is no Graph. `PORTAL_LOCAL_PHOTOS="label=/path/a.jpg;label=/path/b.png"` names an image per shim user;
  the app refuses to start if it is set without `ENV=local` and the shim, or on App Service.

`User.Read` rather than `ProfilePhoto.Read.All`: Microsoft's page lists `ProfilePhoto.Read.All` as least privileged for
reading *a user's* photo, but it reads every user's photo in the tenant. `User.Read` reaches only the signed-in person
(their own profile and photo), which is all `/me/photo` needs.

No `offline_access`, so no refresh token: the Graph token lasts its normal lifetime (about 60 to 90 minutes) after
sign-in, then the slot quietly shows the initial until the person signs in again. Adding `offline_access` and calling
`/.auth/refresh` would keep the photo for the whole session at the cost of a refresh token in the token store; that is
a separate decision.

### Applying it (test, then prod)

`infra/authsettings.json` now asks for `response_type=code id_token` and
`scope=openid profile email https://graph.microsoft.com/User.Read` (the form Microsoft's tutorial uses for the token
store to hold a Graph token; the code flow uses the client secret the apps already have). `infra/app-registration.sh`
adds `User.Read` (ID checked against Graph on every real run) and its end check now expects exactly four permissions.

```sh
infra/sign-in.sh --dry-run --only test <prefix>   # read it: four permissions, the new loginParameters
infra/sign-in.sh --only test <prefix>             # registration, admin consent in the home tenant, authsettingsV2
# sign in on test with a photographed account and an account without a photo (checks below)
infra/sign-in.sh --only prod <prefix>
```

Use `--issuer common` only if that is what the apps run with today. No secret is rotated (that needs `--rotate-secret`).
Order with the app deploy does not matter: without a Graph token pages never ask for the photo, and without the new
code nothing asks for one.

**Consent.** `app-registration.sh` already runs `az ad app permission admin-consent --id <client-id>` in the home
tenant after updating the registration, so home-tenant users see **no prompt**: the grant covers openid, profile, email
and User.Read ("Sign in and read user profile": the signed-in person's own profile and photo; no other user, no mail,
no files). To grant it again by hand: `az ad app permission admin-consent --id <client-id>`. Users in another allowed
tenant see Microsoft's consent prompt listing "Sign in and read your profile" at their next sign-in, unless their
administrator consents first (`https://login.microsoftonline.com/<their-tenant>/adminconsent?client_id=<client-id>`)
or their tenant blocks user consent, in which case they must ask that administrator.

**Existing sessions** keep their old token until the person signs out and in again; until then the slot shows the
initial.

**Checks after applying** (a person must do these; nothing can be proven against Graph without a sign-in):
`/.auth/login/aad` requests `openid profile email https://graph.microsoft.com/User.Read`; a photographed account shows
its photo; an account with no photo shows its initial and `/me/photo` answers 404; after signing out, a second account
on the same browser shows its own photo or initial; `/me/photo` signed out gets the sign-in redirect.

**Going back.** `git revert` the commit that changed `infra/authsettings.json` and `infra/app-registration.sh`, then run
`infra/sign-in.sh --only test <prefix>` and `--only prod`: the registration's permission list is replaced with the three
again and the login parameters drop the Graph scope; the app stops asking for the photo by itself. The home-tenant
consent grant still lists `User.Read` until revoked (Entra admin centre, Enterprise applications, the app,
Permissions, Revoke admin consent, then grant again for the three). Nothing in the database changes either way.

Sources (checked 28 November 2026):
[Work with OAuth tokens in App Service authentication](https://learn.microsoft.com/en-us/azure/app-service/configure-authentication-oauth-tokens)
(token headers, `/.auth/refresh`, `offline_access`);
[Web app accesses Microsoft Graph as the user](https://learn.microsoft.com/en-us/azure/app-service/scenario-secure-app-access-microsoft-graph-as-user)
(`loginParameters` with `response_type=code id_token` and `https://graph.microsoft.com/User.Read`);
[Get profilePhoto](https://learn.microsoft.com/en-us/graph/api/profilephoto-get?view=graph-rest-1.0)
(sizes 48x48 to 648x648, 404 when no photo exists, permissions).

## Demo People directory refresh

The portal displays the name and photo obtained from Microsoft Graph for each paired fictional contact or learner. Its normal customer policy also protects the photo route. The web app uses the cached copy and keeps its existing Microsoft permissions.

The private manifest pairs a stable customer reference and person reference with the fixture's immutable person ID and an exact home-tenant username. For a pre-existing demo account it also records the verified Entra object ID. The operator restores display-only identities if needed, creates missing profiles disabled, and uploads an assigned fictional JPEG only when the tenant profile has no photo. Existing accounts, photos and portal sign-in grants are preserved.

From the directory administrator's Mac, use the existing Azure CLI connection to inventory or refresh. Keep the input and output outside Git. The export includes directory identifiers and photos and is created with owner-only access.

```bash
python3 infra/directory-profiles.py inventory /private/path/manifest.json
python3 infra/directory-profiles.py refresh /private/path/manifest.json /private/path/export.json
```

After migration 0005, run the import as the deployment database owner with its connection URL in `OWNER_DATABASE_URL`, first on test and then on demo prod. Use the existing temporary firewall and Key Vault connection procedure. The import checks the complete profile export and pairs each active row by customer, person reference and fixture ID in one transaction.

```bash
python3 infra/directory-profiles.py import /private/path/manifest.json /private/path/export.json
```

Repeat refresh and import when directory names or photos change, or after a fixture change removes and later recreates a person. The current demo fixture snapshots contain the same People identifiers.
