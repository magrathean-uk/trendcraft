# Infrastructure

Guide to the Azure side of TrendCraft: one production environment in UK West, five resources in one resource group: an App Service plan, the web app, a PostgreSQL Flexible Server, a Key Vault and an uploaded TLS certificate for the custom domain trendcraft.hu. The scripts in this folder build it, release to it and remove it.

There is no pipeline and no test environment. `./check.sh` is the only gate, and users run releases manually with `deploy.sh`. Every script that changes Azure or Entra takes `--dry-run`, which prints the commands and runs nothing: it makes no `az` or network call at all (`teardown.sh` and `demo-accounts-cleanup.sh` are dry runs unless you pass `--yes`). `./check.sh` runs each dry run and fails if one calls `az` or `curl`.

None of the scripts prints an account, tenant or subscription ID or a secret. Error text has anything ID-shaped replaced, and in a real run also connection strings, host names, IP addresses and every resource name built from the prefix (`redact` in `lib.sh`). Secrets travel only in private temporary files (passed to `az` as `@file`) or in a program's environment, never on a command line (`./check.sh` fails if a script gives `--admin-password` a value or reads `sys.argv`).

## Scripts

| File | What it does |
|---|---|
| `environments.sh` | Builds the environment from nothing: resource group, plan, Key Vault, web app, PostgreSQL server, firewall rules, database bootstrap, Key Vault references. Safe to run twice |
| `azure_bootstrap.py` | Creates the three database roles and the database on Azure's PostgreSQL, whose admin is not a superuser; run by `environments.sh` |
| `sign-in.sh` | Creates or updates the TrendCraft Entra app registration and writes the `authsettingsV2` body from `authsettings.json`; runs `app-registration.sh` |
| `app-registration.sh` | Creates or updates one Entra app registration, grants admin consent and stores the client secret in the Key Vault |
| `authsettings.json` | The `authsettingsV2` body, with placeholders for the issuer, the client ID and the secret's setting name |
| `budget.sh` | Sets the £15 monthly budget for the subscription, with emails at 50, 80 and 100 percent of actual spend |
| `database-command.sh` | Runs `migrate` (first seed only), `reset` or `grant-staff` against the production database through a temporary firewall rule |
| `deploy.sh` | Releases the commit at `HEAD` of a clean `main`: applies and validates migrations, checks sign-in, uploads the release and verifies the running version |
| `build-zip.sh` | Builds the zip `deploy.sh` uploads: the files of the pinned commit, the Linux packages and `build-commit.txt` |
| `demo-accounts-cleanup.sh` | Revokes the sign-in sessions of two demo accounts and deletes them. Dry run unless `--yes` |
| `teardown.sh` | Deletes the production environment. Dry run unless `--yes` |
| `lib.sh` | Shared helpers (dry run, ID hiding, names, passwords, the temporary firewall rule); not run on its own |

Install `az`, `jq`, `git`, `curl`, `zip` and the project's Python dependencies. Use an Azure account with the permissions required by the command. Environment setup requires Global Administrator in the home tenant and Owner on the subscription. `deploy.sh` uses `.venv/bin/python` by default. Set `PYTHON` to select a different interpreter.

## First build

`<prefix>` is one short name for everything (3 to 15 characters). Every resource name is built from it, and `deploy.sh` reads it from `PORTAL_PREFIX` in your shell. Dry-run each script first and read what it prints. Running any script a second time is safe: if a step stops half way, fix the cause and run the same command again.

1. **Check the tools.** `az login` is done, you are Owner of the subscription (so you can give yourself and the app their Key Vault roles), and `PYTHON` points at the project's venv Python.
2. **Environment** (about 15 to 20 minutes; the database server is the slow part):
   `infra/environments.sh --dry-run <prefix>`, then
   `export PORTAL_ALLOWED_TENANTS="<tenant id>,<tenant id>"` (your own shell, never a file) and
   `PYTHON=<venv python> infra/environments.sh <prefix>`.
3. **Sign-in:** `infra/sign-in.sh --dry-run <prefix>`, then `infra/sign-in.sh <prefix>`. See "Sign-in".
4. **Budget:** `export PORTAL_ALERT_EMAIL="<an address>"`, then `infra/budget.sh --dry-run <prefix>` and `infra/budget.sh <prefix>`.
5. **First seed.** The app needs its tables and the demo data before `/healthz` can say ok:
   `PYTHON=<venv python> infra/database-command.sh <prefix> prod migrate`, then the same with `reset` in place of `migrate`.
   This is the only hand migration. `database-command.sh` refuses `migrate` once any migration is applied; every later one goes through `deploy.sh`.
6. **Name the staff user** (your own account):
   `PORTAL_STAFF_TENANT_ID=<tenant id> PORTAL_STAFF_OBJECT_ID=<object id> PYTHON=<venv python> infra/database-command.sh <prefix> prod grant-staff`.
7. **First release:** follow "Releasing" below.
8. **Custom domain and certificate:** follow "Custom domain and certificate" below.
9. **Check the site.** The requested scope at `/.auth/login/aad` is exactly `openid profile email https://graph.microsoft.com/User.Read`. `/healthz` and `/healthz/` answer 200 without sign-in, and `/` shows the public sign-in page. With a browser user agent (`curl -A 'Mozilla/5.0'`), `/orders` redirects to Microsoft in platform-enforced mode, or returns the verified sign-in-required 401 in owner-access mode.

### What `environments.sh` creates

Everything is in one resource group `<prefix>-rg`, tagged `purpose=portal`.

| Thing | Details |
|---|---|
| Resource providers `Microsoft.Web`, `DBforPostgreSQL`, `KeyVault` | Registered only if not already; free |
| App Service plan `<prefix>-plan` | Linux, B1 |
| Web app `<prefix>-prod` | Python 3.13, Always On, https only, FTP off, TLS 1.2, system-assigned identity (used only to read Key Vault), `SCM_DO_BUILD_DURING_DEPLOYMENT=false`, `ENABLE_ORYX_BUILD=false`, `PYTHONPATH`, `WEBSITES_PORT=8000`, `ENV`, and `PORTAL_ALLOWED_TENANTS` from your shell if exported |
| PostgreSQL server `<prefix>-prod-pg` | Flexible Server, Burstable B1ms, the newest major version offered in UK West (found at run time), 32 GiB (the smallest), no autogrow, 7 days of backup, public access, "allow Azure services" off |
| Database firewall rules `webapp-<ip>` | One per address in the app's `possibleOutboundIpAddresses`; stale ones are removed on a re-run. Re-run the script if the plan is ever scaled out. A re-run also stops on any rule starting at `0.0.0.0` (what "allow Azure services" makes) and lists, without deleting, any rule these scripts did not make |
| Roles `portal_owner`, `portal_app`, `portal_ops` and database `portal` | Made by `azure_bootstrap.py`; see "Database bootstrap on Azure" |
| Key Vault `<prefix>-kv` | RBAC mode, soft delete 7 days. Holds `prod-admin-url`, `prod-owner-url` and `prod-app-url` (connection strings with random 32-character passwords, made once, never printed) and, from `sign-in.sh`, `prod-signin-client-secret`. You hold "Key Vault Secrets Officer" on it so later runs can read the strings back |
| Key Vault reference `DATABASE_URL` on the app | Points at `prod-app-url` (the `portal_app` login). The app's identity has "Key Vault Secrets User" on that one secret, `sign-in.sh` gives it the same role on `prod-signin-client-secret`, and owner access adds `prod-owner-auth`: single secrets, never the vault, so it cannot read the owner or admin strings |
| TLS certificate | Uploaded by hand; see "Custom domain and certificate" |
| Budget `<prefix>-portal-budget` | Made by `budget.sh`. It belongs to the subscription, so deleting the resource group does not remove it |

The owner string (`prod-owner-url`) is read from the vault on your Mac by `deploy.sh` and `database-command.sh` at run time and never printed. The admin and owner strings never reach the app.

## Releasing

Run `./check.sh` first and release only a commit it passed. `deploy.sh` does not run the suite (it takes about seven minutes), but a real run refuses a checkout with uncommitted or untracked changes and any branch other than `main`, so what is uploaded is exactly the commit it reports.

```sh
./check.sh
git rev-parse HEAD                                       # the full 40-character commit that passed
PORTAL_PREFIX=<prefix> infra/deploy.sh --dry-run --checked-commit <sha> prod   # optional: prints the steps, contacts nothing
PORTAL_PREFIX=<prefix> infra/deploy.sh --checked-commit <sha> prod
```

`--checked-commit` states that you ran the whole `./check.sh` and it passed on exactly that commit. A real run needs it. The value must be the full lower-case SHA of the commit pinned at the start (an abbreviation, another commit or any environment but `prod` is refused before any Azure call). Each release, recovery or revert needs its own.

It needs `az` signed in with rights on the resource group (the web app, the database firewall and the Key Vault secret `prod-owner-url`), `PORTAL_PREFIX` in your shell, and `PYTHON` (default `.venv/bin/python`). The script pins the full commit once at the start and exports its files with `git archive` into a temporary folder. The migration, the build check and the zip all come from that folder and `build-commit.txt` in the zip names that commit, so a `main` that moves while the script waits cannot change what is shipped. A dry run works in any checkout and says what a real run would refuse. A lock in the clone's `.git` folder stops a second release while one is running.

In this order:

1. **Migrate.** Finds this Mac's address, adds a temporary firewall rule `deploy-from-this-machine`, reads the owner connection string from the vault, waits for the rule to take effect, runs `python -m app.cli migrate` as `portal_owner`, then `python -m checks.build_check` against the same migrated database while the rule is still open, and removes the rule. The rule is removed however the script ends, including a failed step or Ctrl-C, and the lock is held until that cleanup finishes. The removal lists and deletes for about two and a half minutes until a listing shows the rule gone (after an interrupted create, until three listings in a row do). If it still cannot confirm that, the last line printed says a rule may be open, with the command to close it. `database-command.sh` and `environments.sh` behave the same.
2. **Sign-in check.** `/orders` must require sign-in: the platform's Microsoft redirect, or in owner-access mode the app's 401 with `X-Portal-Authentication: sign-in-required`, for which the script also verifies that App Service authentication and the Microsoft provider are enabled and the owner secret reference resolves. A site that cannot answer is judged from its `authsettingsV2` instead. Nothing is uploaded otherwise.
3. **Upload.** Builds the zip with `build-zip.sh` and uploads it with `az webapp deploy --type zip --clean true --restart true`. The web root is emptied first, so it holds exactly the zip.
4. **Build configuration.** `SCM_DO_BUILD_DURING_DEPLOYMENT` and `ENABLE_ORYX_BUILD` must both read false.
5. **Post-deployment check.** Polls `/healthz` for up to ten minutes until it reports the commit's first seven characters, with `status` ok and a numeric `sync_age_s`, and `/orders` must still require sign-in. It ends with one line naming the commit now live.

**Running version.** At startup, the application reads the commit from `build-commit.txt` inside the deployment package. `/healthz` reports its first seven characters. `APP_VERSION` supplies a fallback when the file is absent, and an invalid build file reports `unknown`. If App Service continues to run an earlier server build, the version check fails. Check the build settings, then remove any stale `oryx-manifest.toml` and `output.tar.zst` through Kudu or SSH and restart the app. A clean upload removes files left by an earlier deployment.

**Release packaging.** `build-zip.sh` installs 64-bit Linux wheels for Python 3.13 into `.python_packages/lib/site-packages`. It archives the dependencies, the pinned commit's files and `build-commit.txt`. App Service uses the packaged dependencies through `PYTHONPATH` and starts the application with `python -m gunicorn`. To package the current commit locally, run `infra/build-zip.sh /path/to/site.zip`. If the deployment command returns HTTP 502 or 504, check `/healthz` to confirm which version is running.

### Deploying a schema change

The default path migrates while the old code is still serving and then uploads the new code, so for a minute or two the old code runs on the new schema. That is fine when the old code can live with the change (a new column with a default, a new table). When it cannot, stop the app across the change:

```sh
./check.sh
PORTAL_PREFIX=<prefix> infra/deploy.sh --dry-run --stop-app --checked-commit <sha> prod   # shows the stop and the start in their places
PORTAL_PREFIX=<prefix> infra/deploy.sh --stop-app --checked-commit <sha> prod
```

`--stop-app` checks sign-in, stops the app, migrates and build-checks, verifies server builds are off, uploads without a restart, starts the app and runs the post-deployment check. The upload uses `--track-status false` and is tried up to three times, 30 seconds apart, because the deployment service restarts after a stop. If stopping fails before migration starts, the script attempts to restart the previously running app. If the migration fails, it restarts the previously running app only when ledger reads before and after the attempt match. If a read fails or the ledger changed it leaves the app stopped: each migration is transactional, but earlier migrations may already have committed. Failures after a successful migration also leave it stopped. A failed start or post-deployment check stops the app again; if that cannot be confirmed, stop it by hand.

Migrations from `0003` on run with a five-second `lock_timeout`; those that touch the access tables (`0003`, `0004`) lock them first in a live request's order (`app_users`, then `membership`, then `audit`, as each needs), so even on the default path they cannot deadlock with a request. The failing migration rolls back on "lock timeout"; earlier migrations in the same run may already have committed.

### Recovering a stopped app

Fix the reported problem, keep the app stopped and run:

```sh
PORTAL_PREFIX=<prefix> infra/deploy.sh --recover-stopped --checked-commit <sha> prod
```

on a commit the whole `./check.sh` passed. The script verifies the app is stopped and that either platform-enforced sign-in or the owner-mode platform configuration and the resolved Key Vault secret reference are in place, and does not trust an authentication marker from the stopped app. It then migrates (applied migrations are skipped), uploads, starts the app only after a successful clean upload, and checks the running commit and a protected page. A failed check stops it again. If the schema itself cannot be repaired forward, roll back.

### Rolling back a schema change

Run in this order, with the app stopped across it: the rollback first, then the older code.

1. Revert the application's schema and code changes on `main`, keeping the deployment tooling that provides `--recover-stopped`. Run the full `./check.sh` on the revert commit.
2. `az webapp stop --resource-group <resource group> --name <app>`.
3. Run the rollback SQL kept with that release's records as `portal_owner` (`psql -v ON_ERROR_STOP=1 -f`, through a temporary firewall rule for this Mac, as `database-command.sh` opens one), one transaction per migration, newest first. It takes the same locks with the same five-second bound.
4. `PORTAL_PREFIX=<prefix> infra/deploy.sh --recover-stopped --checked-commit <sha> prod`, where `<sha>` is the full SHA of the revert commit. It finds nothing to migrate, uploads the older code and starts the app.

## Sign-in

Sign-in is Microsoft Entra through App Service authentication. Optional password accounts can also sign in at `/owner/sign-in`, verified by the app against `PORTAL_OWNER_AUTH`, a Key Vault reference (see "Owner access"). Protected routes answer a browser user agent with a 302 to Microsoft and any other client with a 401, so post-deployment checks send a browser user agent.

`sign-in.sh` creates or updates the Entra app registration named **TrendCraft**, the name Microsoft shows on its sign-in and consent screens. Registrations are found again by the tag `portal:<prefix>-prod`, so a re-run renames the registration in place and keeps its client ID and secret. The script also adopts an older registration named `<prefix>-prod-signin` if exactly one exists. It asks for work accounts from any organisation and four delegated permissions only: `openid`, `profile`, `email` and `User.Read` (for the signed-in person's own account photo), with admin consent granted in the home tenant. The Microsoft provider uses the `organizations` issuer (`--issuer common` is the alternative), the token store is on, and everything redirects to sign-in except the paths listed in `authsettings.json`: `/`, `/healthz`, `/healthz/`, `/privacy`, `/faq`, `/how-it-works`, `/signed-out`, `/favicon.ico`, `/robots.txt` and `/static/*`. The platform applies new sign-in settings only after a restart, so the script restarts the app.

Re-running `sign-in.sh` keeps the client secret and registers the callbacks for the hostnames bound to the web app, and always the custom domain's: `https://trendcraft.hu/.auth/login/aad/callback` (`PORTAL_CUSTOM_DOMAIN` adds another domain; it never replaces that one). Callbacks already on the registration are kept too: the script writes the union of them and the ones it wants, and removes one only with `--prune-callbacks`. `app-registration.sh --rotate-secret` adds a new one-year secret and points the setting at it; the old one stays valid until it expires or is removed by hand. With `--key-vault` (as `sign-in.sh` uses it) a re-run keeps the setting only if it is exactly the Key Vault reference to that secret and the secret exists; anything else stops the script. `PORTAL_PUBLISHER_DOMAIN`, when set, is checked against the current value; Microsoft requires changes in the Entra admin center.

### Owner access

`sign-in.sh --owner-access <prefix>` lets requests through the platform to the app, which then enforces access itself. Before running it, release a commit that enforces its own authentication on every protected route, configure `PORTAL_OWNER_AUTH` on the app as the Key Vault reference to `prod-owner-auth`, grant the app identity access to that one secret, and check that the reference resolves. The script refuses to change anything until the reference reads `Resolved`. It keeps App Service authentication and the Microsoft provider enabled, sets the platform to let anonymous requests reach the app, and removes `/` from the excluded paths so a Microsoft session reaches the home page. The app refuses its protected routes unless a valid password session or Microsoft identity is present. Running without `--owner-access` returns the platform to required-authentication mode.

`PORTAL_OWNER_AUTH` holds the owner's account and, optionally, up to four more, each with its own username, password verifier, tenant ID, object ID and display name; usernames and verifiers live only in the vault. Without the setting the password form answers not found. Adding or removing an account changes only the secret; App Service reads the new value when an app setting next changes, which restarts the app. Removing an account ends its sessions. Run `infra/sign-in.sh` only with `--owner-access` while the owner password logins are in use. Without it the site switches to `RedirectToLoginPage` and `/owner/sign-in` is sent to Microsoft.

### Recovering portal access

An active staff user can re-enable an account in Admin. If staff access must be recovered through the database, connect as `portal_owner` using the production database procedure. In one transaction run `SET LOCAL ROLE portal_ops`, identify the intended user by tenant and object ID, and clear `app_users.disabled_at` for that row. Verify the affected row before committing. Keep account-status enforcement when reverting Admin presentation changes, since earlier application builds do not check `disabled_at`.

## Custom domain and certificate

The site is served at `https://trendcraft.hu`, bound to the web app as a custom hostname with a TLS certificate that was uploaded by hand. It is not an App Service managed certificate, so Azure does not renew it. **It expires on 26 February 2027.** It covers `trendcraft.hu` only; `www.trendcraft.hu` is redirected to it by a Cloudflare rule. The DNS records are managed in Cloudflare, outside these scripts.

The public address goes through the Cloudflare proxy. The App Service address (`azurewebsites.net`) still answers directly, past Cloudflare, and the deployment checks use it. Closing the web app to Cloudflare only, with access restrictions or authenticated origin pulls, is a production target and is not built.

`environments.sh` creates neither the domain binding nor the certificate. After a rebuild, set them up again:

1. Add the DNS records Azure asks for: an A record for `trendcraft.hu` to the web app's inbound IP address and a TXT record `asuid.trendcraft.hu` holding the app's custom domain verification ID (`az webapp show --resource-group <prefix>-rg --name <prefix>-prod --query customDomainVerificationId --output tsv`).
2. `az webapp config hostname add --resource-group <prefix>-rg --webapp-name <prefix>-prod --hostname trendcraft.hu`.
3. Upload and bind a certificate as under "Renewing the certificate".
4. Run `infra/sign-in.sh <prefix>` so the registration keeps the `https://trendcraft.hu/.auth/login/aad/callback` address.

### Renewing the certificate

Start about a month before the expiry date, and no later than the end of January 2027.

1. Get a new certificate for `trendcraft.hu` from the same issuer (Let's Encrypt, validated by DNS) and export it as a PFX file.
2. Upload it and read its thumbprint:
   ```sh
   read -rs PFX_PASSWORD
   az webapp config ssl upload --resource-group <prefix>-rg --name <prefix>-prod --certificate-file trendcraft-hu.pfx --certificate-password "$PFX_PASSWORD"
   ```
3. Bind it: `az webapp config ssl bind --resource-group <prefix>-rg --name <prefix>-prod --certificate-thumbprint <thumbprint> --ssl-type SNI`.
4. Check what the site now serves: `openssl s_client -connect trendcraft.hu:443 -servername trendcraft.hu </dev/null 2>/dev/null | openssl x509 -noout -dates -subject -ext subjectAltName`. The dates must be new and the subject alternative name must be `trendcraft.hu`.
5. Delete the old certificate (`az webapp config ssl delete --resource-group <prefix>-rg --certificate-thumbprint <old thumbprint>`) and update the expiry date in this section.

Moving to an App Service managed certificate would renew itself, at the cost of rebinding the hostname; that is a decision for the owner.

## Database bootstrap on Azure

Azure's PostgreSQL Flexible Server does not give you a superuser. The admin login chosen at creation is a member of Microsoft's `azure_pg_admin` group and holds `LOGIN`, `NOSUPERUSER`, `INHERIT`, `CREATEDB` and `CREATEROLE`; only Microsoft holds superuser ([Manage users](https://learn.microsoft.com/en-us/azure/postgresql/flexible-server/how-to-create-users), [Access management](https://learn.microsoft.com/en-us/azure/postgresql/security/security-access-control)). On PostgreSQL 16 and later a `CREATEROLE` user may only grant roles it has `ADMIN OPTION` on, may not change attributes it does not itself hold, and receives only `ADMIN OPTION` (no `SET`, no `INHERIT`) on the roles it creates ([PostgreSQL 16 notes](https://www.postgresql.org/docs/16/release-16.html), [GRANT](https://www.postgresql.org/docs/16/sql-grant.html)). Azure also keeps the `public` schema owned by `azure_pg_admin` on every version, not by `pg_database_owner`.

`azure_bootstrap.py` runs these statements as the admin (the same end state as `python -m app.cli bootstrap`, which the local `./check.sh` uses):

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

### Why `app/cli.py bootstrap` is not used on Azure

1. `CREATE DATABASE ... OWNER portal_owner` fails with `must be able to SET ROLE "portal_owner"`: the admin created the role but holds only `ADMIN OPTION` on it. The extra `GRANT portal_owner TO <admin> WITH INHERIT FALSE, SET TRUE` fixes that.
2. A second run fails in `ALTER ROLE ... NOSUPERUSER ...` with `Only roles with the SUPERUSER attribute may change the SUPERUSER attribute`: `CREATE ROLE` accepts those words, `ALTER ROLE` does not for a non-superuser. On an existing role `azure_bootstrap.py` sets only `LOGIN` or `NOLOGIN` and the password, then checks the five attributes in `pg_roles` and stops if any is wrong.
3. The order of the database steps matters. After `REVOKE ALL ON DATABASE ... FROM PUBLIC` and the owner change the admin can no longer connect to `portal` (its `CONNECT` came from `PUBLIC`), so the schema work comes first. And because the `public` schema belongs to the admin group on Azure, `portal_owner` needs an explicit `GRANT USAGE, CREATE ON SCHEMA public` or its first migration fails.

`azure_bootstrap.py` does it in the right order and is safe to run twice.

## People directory refresh

The portal shows the name and photo obtained from Microsoft Graph for each paired fictional contact or learner. The web app uses the cached copy and keeps its existing Microsoft permissions.

A private manifest pairs a stable customer reference and person reference with the demo data's immutable person ID and an exact home-tenant username. For a pre-existing demo account it also records the verified Entra object ID. The user restores display-only identities if needed, creates missing profiles disabled, and uploads an assigned fictional JPEG only when the tenant profile has no photo. Existing accounts, photos and portal sign-in grants are preserved.

From the directory administrator's Mac, using the existing Azure CLI connection, inventory or refresh. Keep the input and output outside Git: the export includes directory identifiers and photos and is created with owner-only access.

```bash
python3 tools/directory_profiles.py inventory /private/path/manifest.json
python3 tools/directory_profiles.py refresh /private/path/manifest.json /private/path/export.json
```

Then import as the database owner, with its connection string in `OWNER_DATABASE_URL`, through the same temporary firewall rule and Key Vault procedure `deploy.sh` uses. The import checks the whole profile export and pairs each active row by customer, person reference and fixture ID in one transaction.

```bash
python3 tools/directory_profiles.py import /private/path/manifest.json /private/path/export.json
```

Repeat refresh and import when directory names or photos change, or after a demo data change removes and later recreates a person.

`PORTAL_VERIFIED_ACCOUNT_NAMES` is an optional private App Service setting containing a JSON object. Each key is the lowercase tenant UUID and account object UUID joined by a colon, and its value is the verified directory display name. Admin uses these names for display when a sign-in has no linked People record or configured password name. Invalid entries and malformed settings are ignored. The setting grants no access.

## Demo email domain

`PORTAL_DEMO_EMAIL_DOMAIN` is an optional private runtime setting (an App Service setting, never a file in Git). When it is set, every sync re-homes the invented addresses of demo account managers, contacts and learners, including the generated demo year, onto that domain before the rows reach the database: the part before the `@` is kept, empty addresses stay empty, and no identity, customer link, order or sign-in identifier changes. Retained records are updated in place by the next ordinary sync (the 30-minute timer or "sync now"); the change report names each old legacy address as "Placeholder address". Earlier reports and the audit log are not rewritten, and the app sends no mail.

The production reset command reads the domain from the same App Service setting before it reconciles the snapshots.

Unset or blank leaves the demo files' addresses as they are. A value that is not a plain domain name (letters, digits and hyphens in at least two dot-separated labels, no spaces, `@`, port or path) stops the sync with an error that does not repeat the value; the timer logs only the error type.

## Demo accounts

`infra/demo-accounts-cleanup.sh <upn-1> <upn-2>` shows the plan; add `--yes` to revoke both accounts' sessions and delete them. It insists on exactly two names and refuses the account you are signed in as. An account that is already gone counts as done, so a run that stopped between the two can be run again; it says so for each such name, so check it is not a typo. Tokens already issued can work for up to an hour.

## Cost

From Microsoft's public retail price list (`https://prices.azure.com/api/retail/prices`, region `uksouth`, GBP), read on 25 November 2026. One month is 730 hours. No VAT.

| Resource | List price | Per month |
|---|---|---|
| App Service plan, Linux B1 | 1.35p per hour | £9.86 |
| PostgreSQL Flexible Server compute, Burstable B1ms | 1.43p per hour | £10.44 |
| PostgreSQL storage, 32 GiB | 10p per GB per month | £3.20 |
| PostgreSQL backup storage | 7.52p per GB per month beyond the free allowance (equal to the provisioned storage) | nil at this size |
| Key Vault, a handful of reads | 2.26p per 10,000 operations | under £0.01 |
| Budget, managed identity, Entra registration, uploaded certificate | no charge at this scale | nil |
| **Total** | | **about £23.50** |

The budget is £15 a month, so its 100 percent email arrives in the second half of each month while everything is running. Change `BUDGET_AMOUNT` in `budget.sh` and run it again to move the limit.

## Teardown

`infra/teardown.sh --delete-production <prefix>` **deletes the production environment**: the resource group and everything in it (the web app, the plan, the PostgreSQL server and its data, the Key Vault and its secrets, the uploaded certificate), then purges the Key Vault name, removes the custom firewall role if one is left, and deletes the budget. It shows the plan and changes nothing unless you add `--yes`. The TrendCraft app registration in Entra and the DNS records for `trendcraft.hu` are not touched; delete them by hand if they are to go too.
