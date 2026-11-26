# Infrastructure

Scripts for Azure (UK West) and GitHub: the Thursday morning sign-in experiment, then the two real environments (`test` and `prod`), their health alerting, the budget and the deployment pipeline. The sign-in experiment and the two environments were built with them; every script is also dry-run tested, and CI checks that no dry run calls `az`, `gh` or `curl`.

Every script takes `--dry-run`, which prints the commands and runs nothing: it makes no `az`, `gh` or network call at all (`teardown.sh` and `demo-accounts-cleanup.sh` are dry runs unless you pass `--yes`). None prints an account, tenant or subscription ID or a secret: error text has anything ID-shaped replaced, and secrets travel only in private temporary files (passed to `az` as `@file`) or in a program's environment, never on a command line, where other programs on the machine could read them.

| File | What it is |
|---|---|
| `authsettings.json` | The `authsettingsV2` body, with placeholders for issuer, client ID and the secret's setting name |
| `app-registration.sh` | Creates or updates an Entra app registration, grants admin consent, stores the client secret (app setting, or Key Vault with `--key-vault`) |
| `experiment.sh` | The sign-in experiment: its own resource group, plan and web app, the registration script, the sign-in settings |
| `environments.sh` | The real environments: resource group, plan, Key Vault, two web apps, two PostgreSQL servers, firewall rules, database bootstrap, Key Vault references |
| `azure_bootstrap.py` | Creates the three database roles and the database on Azure's PostgreSQL, whose admin is not a superuser (run by `environments.sh`) |
| `sign-in.sh` | Entra app registration and `authsettingsV2` for test and prod |
| `monitoring.sh` and `monitoring.json` | Application Insights, availability tests, action group, alert rules, and the £15 budget |
| `github-setup.sh` | Managed identities trusted by GitHub (OIDC), their roles, the two GitHub environments and their secrets |
| `database-command.sh` | Runs `migrate`, `reset` or `grant-staff` on test or prod from the Mac, through a temporary firewall rule |
| `demo-accounts-cleanup.sh` | Signs the two demo accounts out everywhere and deletes them. Dry run unless `--yes` |
| `teardown.sh` | Deletes the experiment group, or with `--environments` the real group, its Key Vault name, custom role and budget. Dry run unless `--yes` |
| `redact_principal.py` | Turns a real sign-in header into a safe test fixture |
| `lib.sh` | Shared helpers (dry-run, ID hiding, names, passwords); not run on its own |

The pipeline itself is in `.github/workflows/`: `ci.yml` (every pull request and branch push) and `deploy.yml` (every push to `main`).

Needs on the Mac: `az` (signed in as a Global Administrator of the home tenant and Owner of the subscription), `gh` (signed in, able to administer the repository), `jq`, `git`, `curl`, and the project's Python with `psycopg` installed (set `PYTHON` to it).

Custom hostname cut: the demo uses the default azurewebsites.net addresses; owner-domain DNS changes are outside this build.

For test and prod, `sign-in.sh --dry-run <prefix>` previews registration changes; run without `--dry-run` to apply them. Registrations use stable portal tags and adopt uniquely matching old names. `PORTAL_PUBLISHER_DOMAIN`, when set, is checked against the current value; Microsoft requires changes in the Entra admin center.

## Thursday morning: the sign-in experiment

1. Dry-run everything and read it:
   `infra/experiment.sh --dry-run <prefix>`, then `infra/teardown.sh <prefix>` (dry run by default).
2. Set the allow-list in your own shell, never in a file or a workflow, then run for real:
   `export PORTAL_ALLOWED_TENANTS="<tenant id>,<tenant id>"` then `infra/experiment.sh <prefix>`.
3. Do the checks below.
4. If tokens from a second tenant fail on issuer: `infra/experiment.sh --auth-only --issuer common <prefix>` (re-applies the settings only, a few seconds), then repeat the second-tenant check.
5. Tidy up: `infra/teardown.sh --delete-app-registration <prefix>` shows the plan; add `--yes` to delete.

`<prefix>` is 3 to 15 characters of lower-case letters, digits and hyphens. It names everything: `<prefix>-exp-rg`, `<prefix>-exp-plan`, `<prefix>-exp` (the web app, which must be unique across Azure) and the registration `<prefix>-exp-signin`.

Running `experiment.sh` twice is safe: each step checks first or is idempotent. The client secret is created once and left alone on re-runs (`app-registration.sh --rotate-secret` replaces it). With `--key-vault` (as `sign-in.sh` uses it), a re-run keeps the setting only if it is exactly the Key Vault reference to that vault's secret and the secret exists; anything else, such as a plain secret, stops the script. A new registration is created with its tag in the same Graph call, so a run interrupted straight after cannot leave an untagged copy for the next run to duplicate. A dry run cannot look anything up, so it always prints the "create" path.

## What the experiment creates

| Thing | Made by | Details |
|---|---|---|
| Resource provider `Microsoft.Web` registration | `experiment.sh`, only if not registered | Free |
| Resource group, UK West, tagged `purpose=signin-experiment` | `experiment.sh` | Free |
| App Service plan, Linux, B1 | `experiment.sh` | The only cost |
| Web app, Python 3.13, Always On, https only, FTP off | `experiment.sh` | In the plan; start command is `python -m gunicorn` with the `uvicorn-worker` class, one worker, forwarded headers trusted, port 8000 |
| App settings | `experiment.sh` | `SCM_DO_BUILD_DURING_DEPLOYMENT=false`, `ENABLE_ORYX_BUILD=false`, `PYTHONPATH` (the shipped packages), `WEBSITES_PORT=8000`, `ENV=test`, `APP_VERSION=experiment`, `PORTAL_EXPERIMENT=1`, `PORTAL_ALLOWED_TENANTS` (from your environment) |
| Zip deploy of the committed repository plus its packages | `experiment.sh` (through `build-zip.sh`) | Built on your machine, not on the server: the packages from `requirements.txt` travel inside the zip |
| Entra app registration, "any organisational directory", ID tokens on, delegated Graph `openid`, `profile`, `email` only, admin consent | `app-registration.sh` | Free. The script checks the three permission IDs against Microsoft Graph and checks afterwards that nothing else (such as `User.Read`) is present |
| Client secret (one year) in the setting `MICROSOFT_PROVIDER_AUTHENTICATION_SECRET` | `app-registration.sh` | Free. `--key-vault <name>` stores it in Key Vault and points the setting at it instead |
| `authsettingsV2` | `experiment.sh` | Microsoft provider, `organizations` issuer (or `common`), redirect to login except `/healthz`, token store on, no allowed-tenants setting, login parameter `scope=openid profile email` |

`uvicorn-worker` is pinned in `requirements.txt` because `uvicorn.workers` is deprecated in the pinned uvicorn.

`PORTAL_EXPERIMENT=1` makes the bare app show the claim types it received (never values) and enables `/experiment/principal`, which returns the signed-in person's own raw header so a fixture can be made. It is set only here, never on the real environments.

## Cost of the experiment

From Microsoft's public retail price list for UK West (identical to UK South for these items) on 25 November 2026, in GBP.

| Resource | List price | Experiment (one day) | One month if left running |
|---|---|---|---|
| App Service plan, Linux B1 | 1.35p per hour | about £0.32 | about £9.86 |
| Web app, resource group, app registration, secret, authentication | no charge | nil | nil |
| Bandwidth for a few sign-ins | negligible | nil | nil |

Delete the group the same day and the experiment costs well under £1.

## Thursday checks (run by the lead after the scripts)

Replace `HOST` with the address the script printed.

1. **Scope.** The requested scope must be exactly `openid profile email`:
   `curl -s -o /dev/null -D - https://HOST/.auth/login/aad | tr -d '\r' | sed -n 's/^[Ll]ocation:.*[?&]scope=\([^&]*\).*/\1/p'`
   Expect `openid%20profile%20email` (or with `+`). Anything else: fix `loginParameters` in `authsettings.json` and re-run with `--auth-only`.
2. **Health check is open.** `curl -s -o /dev/null -w '%{http_code}\n' https://HOST/healthz` and the same for `https://HOST/healthz/`. Both must print `200`, not a redirect. If `/healthz/` redirects to the login page, add `"/healthz/"` to `excludedPaths` in `authsettings.json` and re-apply (the app itself serves both paths).
3. **Unauthenticated page redirects.** `curl -s -o /dev/null -w '%{http_code}\n' -A 'Mozilla/5.0' https://HOST/` prints `302`. Without a browser user agent the platform answers `401` instead of redirecting (seen in the experiment on 25 November 2026).
4. **Home tenant sign-in.** Sign in at `https://HOST/` as a home-tenant account. The page shows the tenant label, masked object ID, first name, "Tenant allowed: yes" and the list of claim types. Look for the mapped and short names of tenant ID and object ID.
5. **Second tenant.** Sign in from the rehearsal tenant with a native user. Expected: signed in, "Tenant allowed: no" unless its ID is on the list. If the platform rejects the token on issuer, run step 4 of "Order" (switch to `common`) and try again. Record which issuer worked. If it still fails after two hours, stop and tell G.
6. **login_hint.** `curl -s -o /dev/null -D - 'https://HOST/.auth/login/aad?login_hint=demo.user%40example.invalid' | tr -d '\r' | grep -i '^location:' | grep -o 'login_hint=[^&]*'` shows whether the platform passes it on. Then open the same address in a private window: is the username box pre-filled? If so the format for the QR code is `https://HOST/.auth/login/aad?login_hint=<url-encoded user name>`. It only pre-fills; the passcode is still typed.
7. **Capture a header.** While signed in, open `https://HOST/experiment/principal`, copy the text, then on the Mac:
   `pbpaste | python3 infra/redact_principal.py > tests/fixtures/principal_captured.json`
   The helper replaces every UUID, name, email and opaque value with invented ones, keeps claim types and structure, and lists on stderr which claim types it replaced. Read the file before committing it. The tests pick up every `tests/fixtures/principal_*.json` with no code change.
8. **Permissions.** `az ad app show --id <client id> --query "requiredResourceAccess[].resourceAccess[].id"` lists three IDs only. (`app-registration.sh` checks this itself.)

## Experiment results (25 November 2026, UK West)

Verified by the lead without signing in:
- The requested scope at `/.auth/login/aad` is exactly `openid+profile+email`.
- `/healthz` and `/healthz/` return 200 without sign-in; the app serves both.
- Every excluded path reaches the app without sign-in, and the trailing wildcard works: `/static/app.css` is let through while `/staticx` and `/privacy/x` are stopped.
- A browser (any `Mozilla/...` user agent) is redirected to Microsoft sign-in with 302; any other client gets 401. Smoke tests and checks therefore send a browser user agent.
- `login_hint` is passed on and pre-fills the username box on Microsoft's sign-in page. QR code format: `https://HOST/.auth/login/aad?login_hint=<url-encoded user name>`. The passcode is still typed.
- The sign-in settings took effect only after an app restart; `experiment.sh --auth-only` and `sign-in.sh` restart the app after applying them.
- The first start after the server-side build exceeded the deployment's 10-minute wait, and the app came up two minutes later on its own. A failed `az webapp deploy` is not proof the app is down: check `/healthz`. The pipeline no longer builds on the server for this reason (next section).

Checked by the owner signing in (26 November 2026):
- A home-tenant account signs straight in with no consent or extra-information screen, and the app parses the identity.
- The real sign-in header was captured, redacted with `redact_principal.py` and kept as `tests/fixtures/principal_captured.json`; the identity tests run against it.
- The experiment app and its app registration were then deleted.

Moved to the deployed environments: demo accounts with a Temporary Access Pass sign in on test and prod. Not verified: other-tenant behaviour of the `organizations` issuer (needs a second tenant).

---

# Thursday evening: building test and prod

`<prefix>` is the same short name for everything below (3 to 15 characters). Use a neutral one: the workflows build every resource name from it and it is stored as a masked secret, but the web addresses it makes (`<prefix>-test.azurewebsites.net`, `<prefix>-prod.azurewebsites.net`) are public.

## Run order

Dry-run each script first and read it; every one prints the exact commands.

1. **Check the tools.** `az login` and `gh auth login` are done, you are Owner of the subscription, and `PYTHON` points at the project's venv Python.
2. **Environments** (about 15 to 20 minutes; the database servers are the slow part):
   `infra/environments.sh --dry-run <prefix>`, then
   `export PORTAL_ALLOWED_TENANTS="<tenant id>,<tenant id>"` (your own shell, never a file or a workflow) and
   `PYTHON=<venv python> infra/environments.sh <prefix>`.
3. **Sign-in** (use the issuer the experiment proved, `organizations` or `common`):
   `infra/sign-in.sh --dry-run <prefix>`, then `infra/sign-in.sh [--issuer common] <prefix>`.
4. **Monitoring and budget:**
   `export PORTAL_ALERT_EMAIL="<your address>"` then `infra/monitoring.sh --dry-run <prefix>` and `infra/monitoring.sh <prefix>`.
5. **GitHub:** `infra/github-setup.sh --dry-run <prefix> <owner>/<repository>`, then without `--dry-run`. This makes the identities, the `test` and `prod` GitHub environments (`prod` waits for the repository owner) and their secrets.
6. **First seed** (the apps need the tables and the demo data before `/healthz` can say ok):
   `PYTHON=<venv python> infra/database-command.sh <prefix> test migrate`, then `... test reset`, and the same two for `prod`.
   The first `prod migrate` here is the one agreed bootstrap step outside the approval gate: an empty database has to get its schema before the pipeline's smoke test can pass. `database-command.sh` refuses `prod migrate` once prod has any applied migration; every later prod migration goes through the deploy pipeline's `migrate-prod` job, which waits for your approval. (`reset` and `grant-staff` stay available by hand.)
7. **Name the staff user** (your own account):
   `PORTAL_STAFF_TENANT_ID=<tenant id> PORTAL_STAFF_OBJECT_ID=<object id> PYTHON=<venv python> infra/database-command.sh <prefix> prod grant-staff` (and `test` if you want staff there too).
8. **First deployment:** merge to `main`. `deploy.yml` tests, migrates and deploys `test`, waits for you to approve in GitHub, then does `prod`. Approve twice for prod (once for its migration job, once for its deploy job; GitHub asks per job).
9. **Check:** the Thursday checks above apply to both apps (scope, `/healthz`, `/` redirects). Application Insights shows the availability tests reporting after the first deploy.

Running any script a second time is safe. If a step stops half way, fix the cause and run the same command again. That includes `demo-accounts-cleanup.sh`: an account an earlier run already deleted counts as done.

Rehearsing the failure alert (acceptance check 7): on the test app, point `DATABASE_URL` at a database that does not exist (`az webapp config appsettings set` with a plain value), check `/healthz` returns 503, wait up to 15 minutes for the email, then put the Key Vault reference back by running `infra/environments.sh --only test <prefix>` (a re-run leaves `APP_VERSION` alone and waits until the reference reads Resolved). Never stop a database server for this.

## What each script creates (test and prod)

All in one resource group `<prefix>-rg`, UK West, tagged `purpose=portal`.

| Thing | Made by | Details |
|---|---|---|
| Resource providers `Microsoft.Web`, `DBforPostgreSQL`, `AlertsManagement`, `KeyVault`, `Insights`, `OperationalInsights`, `ManagedIdentity`, `Consumption` | `environments.sh`, `monitoring.sh` | Registered only if not already; free |
| App Service plan `<prefix>-plan`, Linux B1 | `environments.sh` | One plan, both apps |
| Web apps `<prefix>-test`, `<prefix>-prod` | `environments.sh` | Python 3.13, Always On, https only, FTP off, TLS 1.2, system-assigned identity (used only to read Key Vault), startup command as in the experiment, `SCM_DO_BUILD_DURING_DEPLOYMENT=false`, `ENABLE_ORYX_BUILD=false`, `PYTHONPATH`, `WEBSITES_PORT=8000`, `ENV`, `APP_VERSION=initial` on a new app only (the pipeline sets the real one, and a re-run does not reset it), `PORTAL_ALLOWED_TENANTS` from your shell if exported. `PORTAL_EXPERIMENT` is never set |
| PostgreSQL servers `<prefix>-test-pg`, `<prefix>-prod-pg` | `environments.sh` | Flexible Server, Burstable B1ms, newest major version offered in UK West (found at run time; 18 on 25 November 2026), 32 GiB (the smallest), no autogrow, 7 days backup, public access, "allow Azure services" off |
| Database firewall rules `webapp-<ip>` | `environments.sh` | One per address in that app's `possibleOutboundIpAddresses`; stale ones are removed on re-run. Re-run the script if the plan is ever scaled out. A re-run also stops on any rule starting at `0.0.0.0` (what "allow Azure services" makes) and lists, without deleting, any rule these scripts and the pipeline did not make |
| Roles `portal_owner`, `portal_app`, `portal_ops` and database `portal` | `azure_bootstrap.py` | See the next section |
| Key Vault `<prefix>-kv` | `environments.sh` | RBAC mode, soft delete 7 days. Holds `<env>-admin-url`, `<env>-owner-url`, `<env>-app-url` (the connection strings, random 32-character passwords made once, never printed) and, from `sign-in.sh`, `<env>-signin-client-secret` |
| Key Vault reference `DATABASE_URL` on each app | `environments.sh` | Points at that app's `<env>-app-url` (the `portal_app` login). The app's identity has "Key Vault Secrets User" on that one secret only, not the vault, so it cannot read the owner or admin strings |
| Entra registration `<prefix>-<env>-signin` and `authsettingsV2` | `sign-in.sh` | As in the experiment, one per app |
| Log Analytics workspace, Application Insights (workspace-based), action group, two Standard availability tests, two alert rules | `monitoring.sh` (one ARM template) | No SDK telemetry. Tests: `GET /healthz`, every 15 minutes, five locations (UK South, UK West, North Europe, West Europe, France Central), redirects not followed, 200 and `"status":"ok"` required, retries on. Each alert fires when the test fails from one or more locations and emails the action group |
| Budget `<prefix>-portal-budget` | `monitoring.sh` | £15 a month (the subscription's billing currency), email at 50, 80 and 100 percent of actual spend |
| Managed identities `<prefix>-test-deploy`, `<prefix>-prod-deploy` | `github-setup.sh` | One per environment, each with one federated credential that only a job in the matching GitHub environment can use. Roles: Website Contributor on its own web app, and a custom role (read the server, add and remove firewall rules) on its own database server. Nothing else: no subscription or group role |
| GitHub environments `test`, `prod` | `github-setup.sh` | Deployments only from `main`; `prod` requires the repository owner's approval |
| GitHub environment secrets | `github-setup.sh` | Per environment: `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`, `AZURE_SUBSCRIPTION_ID`, `PORTAL_PREFIX`, `OWNER_DATABASE_URL` |

Passwords: the three database logins per environment are generated on the Mac the first time and kept only in the Key Vault (and `OWNER_DATABASE_URL` in the GitHub environment). The admin and owner strings never reach an app. You (the person who ran the scripts) hold "Key Vault Secrets Officer" on the vault so later runs can read them back.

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

`azure_bootstrap.py` does it in the right order and is safe to run twice. On the throwaway local cluster that mimics Azure it was followed by `migrate`, `reset` and `checks.build_check`, all green. `app/cli.py` does not need to change for Thursday; the local and CI path keeps using it as it is. If you would rather have one command for both, `bootstrap()` needs those three changes and `azure_bootstrap.py` can then be deleted.

## The pipeline

**`ci.yml`** runs on every pull request and every push to a branch other than `main`: a PostgreSQL 18 service container (the same major version as Azure), `./check.sh` with `ADMIN_DATABASE_URL` pointing at it, and a second job that runs shellcheck, dry-runs every script here with stand-in `az`, `gh` and `curl` that fail the job if any dry run calls them, checks that a monitoring dry run never prints the real alert address, and checks that no secret is put on a command line.

**`deploy.yml`** runs on every push to `main`. It first calls `ci.yml` on the merged code, then for each environment in turn:

1. **migrate:** signs in to Azure with OIDC, finds the runner's address, adds one firewall rule for it, waits for the rule to take effect, runs `python -m app.cli migrate` as `portal_owner` from the environment secret `OWNER_DATABASE_URL`, then `python -m checks.build_check` against that same migrated database while the rule is still open, and removes the rule in a step that runs `if: always()`.
2. **deploy:** first checks that `/` redirects an unauthenticated visitor to the sign-in page (platform sign-in answers ahead of the app, so nothing is uploaded if it is off), builds the zip with `infra/build-zip.sh` (the committed files plus the packages, see below), uploads it with `az webapp deploy --type zip`, then sets `APP_VERSION` to the 7-character commit hash (the setting change restarts the app, so only a process running the new files can report the new version), then smoke tests: it polls `/healthz` for up to ten minutes until it reports that version, and the answer must also have `status` ok and a numeric `sync_age_s`; `/` must still redirect to sign-in.

**The build happens on the runner, not on Azure.** `infra/build-zip.sh` installs `requirements.txt` for 64-bit Linux and Python 3.13 (wheels only, so nothing is compiled) into `.python_packages/lib/site-packages`, and zips that folder next to the committed files. The app settings switch the server-side build off (`SCM_DO_BUILD_DURING_DEPLOYMENT=false`, `ENABLE_ORYX_BUILD=false`), `PYTHONPATH` points at the shipped folder, and the start command is `python -m gunicorn`, so the shipped gunicorn and `uvicorn-worker` are used instead of the copy in the App Service image. The server-side build took about four minutes on B1, which made `az webapp deploy` fail with HTTP 502 and then 504 (gateway timeout) while the app was in fact coming up. The zip is about 15 MB. `experiment.sh` uses the same script, so the experiment and the real apps ship the same way. To build the zip by hand: `infra/build-zip.sh /some/folder/site.zip`.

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

Order matters once: until the first deploy with the new zip, the running app has no shipped packages, so it will not start after these settings take effect. Make the change, then run the deploy straight away (push to `main`, or re-run the last Deploy workflow run). The test app is down for those few minutes; do prod only after test has passed its smoke test.

`test` runs automatically. The `prod` jobs wait for approval, and GitHub asks once per job, so each prod deployment needs two taps. (To make it one, merge the two prod jobs into one job with two steps.)

No step prints an account, tenant or subscription detail: there is no `az account show`, the identifiers are environment secrets (GitHub masks them), the addresses found at run time are masked, and `az` runs with errors only. `PORTAL_ALLOWED_TENANTS` is never set by a workflow. Actions are pinned by commit hash.

If `azure/login` reports that the identity has no subscriptions, give the matching deploy identity "Reader" on the resource group and run again; the scripts deliberately grant nothing at that level.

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

The availability tests are the largest item you control: each test costs £7.30 a month at five locations every 15 minutes. Three locations would save about £5.84 a month; the brief asked for five. With the £15 budget the 100 percent email arrives around day nine if everything is left running, so tear down on Tuesday (below). Retries add runs only while a test is failing.

## Teardown and the demo accounts

- `infra/teardown.sh --environments <prefix>` shows the plan; add `--yes` to delete the real group, purge the Key Vault name, remove the custom role and delete the budget. Without `--environments` it targets the experiment group as before. GitHub's environments and secrets are left (they stop working); delete them in the repository settings if you want them gone.
- `infra/demo-accounts-cleanup.sh <upn-1> <upn-2>` shows the plan; add `--yes` to revoke both accounts' sessions and delete them. It insists on exactly two names and refuses the account you are signed in as. An account that is already gone counts as done, so a run that stopped between the two can be run again; it says so for each such name, so check it is not a typo. Tokens already issued can work for up to an hour.

## Environments: not verified until the real run

- The ARM template passed Azure's own validation (`az deployment group validate`, which creates nothing) but has not been deployed. The alert rule's criteria type for availability tests follows Microsoft's published schema.
- The custom firewall role's list of actions (including the two `locations/.../read` actions that long-running operations poll) is from the resource provider's naming, not tested. If the migrate job's firewall step reports a permission error, the quick fix is the built-in "Contributor" on that database server, and then tighten the role.
- That `az login` for an identity that holds only resource-level roles can see the subscription (see the Reader note above).
- That a freshly created server accepts `azure_bootstrap.py` unchanged. The local reproduction uses the documented admin attributes, not Azure itself.
- Key Vault references: a role assignment can take minutes to work, and App Service fetches a secret again only when the app's settings change. `environments.sh` (for `DATABASE_URL`) and `sign-in.sh` (for the sign-in secret) wait up to three minutes, writing the same reference again between checks, and stop with an error if it never reads Resolved.
- That `/healthz` returns the full documented body (`sync_age_s`, `version`) after deployment: it needs the database seeded (step 6) and a recent reconcile, otherwise it correctly answers 503.
- Prod approval protection and deployment-branch rules need the repository to be public (or on a paid plan); `github-setup.sh` will stop with GitHub's message if not.
- Managed identity from the app to the database is the production target and is not built; the app uses a password from Key Vault. Say so in the main README's limits table.
