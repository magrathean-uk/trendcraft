# Infrastructure: the sign-in experiment

Scripts for the Thursday morning sign-in experiment on Azure (UK South). They are written and dry-run tested; none has been run for real. Everything lives in one resource group that `teardown.sh` removes.

Every script takes `--dry-run`, which prints the commands and runs nothing. None prints an account, tenant or subscription ID or a secret: error text has anything ID-shaped replaced, and secrets travel only in private temporary files.

| File | What it is |
|---|---|
| `authsettings.json` | The `authsettingsV2` body, with placeholders for issuer, client ID and the secret's setting name |
| `app-registration.sh` | Creates or updates the Entra app registration, grants admin consent, stores the client secret |
| `experiment.sh` | Builds the resource group, plan and web app, deploys the repository, runs the registration script, applies the sign-in settings |
| `teardown.sh` | Deletes the resource group (and, with a flag, the app registration). Dry run unless `--yes` |
| `redact_principal.py` | Turns a real sign-in header into a safe test fixture |
| `lib.sh` | Shared helpers (dry-run, ID hiding); not run on its own |

Needs on the Mac: `az` (signed in as a Global Administrator of the home tenant), `jq`, `git`.

## Order

1. Dry-run everything and read it:
   `infra/experiment.sh --dry-run <prefix>`, then `infra/teardown.sh <prefix>` (dry run by default).
2. Set the allow-list in your own shell, never in a file or a workflow, then run for real:
   `export PORTAL_ALLOWED_TENANTS="<tenant id>,<tenant id>"` then `infra/experiment.sh <prefix>`.
3. Do the checks below.
4. If tokens from a second tenant fail on issuer: `infra/experiment.sh --auth-only --issuer common <prefix>` (re-applies the settings only, a few seconds), then repeat the second-tenant check.
5. Tidy up: `infra/teardown.sh --delete-app-registration <prefix>` shows the plan; add `--yes` to delete.

`<prefix>` is 3 to 15 characters of lower-case letters, digits and hyphens. It names everything: `<prefix>-exp-rg`, `<prefix>-exp-plan`, `<prefix>-exp` (the web app, which must be unique across Azure) and the registration `<prefix>-exp-signin`.

Running `experiment.sh` twice is safe: each step checks first or is idempotent. The client secret is created once and left alone on re-runs (`app-registration.sh --rotate-secret` replaces it). A dry run cannot look anything up, so it always prints the "create" path.

## What gets created

| Thing | Made by | Details |
|---|---|---|
| Resource provider `Microsoft.Web` registration | `experiment.sh`, only if not registered | Free |
| Resource group, UK South, tagged `purpose=signin-experiment` | `experiment.sh` | Free |
| App Service plan, Linux, B1 | `experiment.sh` | The only cost |
| Web app, Python 3.13, Always On, https only, FTP off | `experiment.sh` | In the plan; start command is gunicorn with the `uvicorn-worker` class, one worker, forwarded headers trusted, port 8000 |
| App settings | `experiment.sh` | `SCM_DO_BUILD_DURING_DEPLOYMENT=1`, `WEBSITES_PORT=8000`, `ENV=test`, `APP_VERSION=experiment`, `PORTAL_EXPERIMENT=1`, `PORTAL_ALLOWED_TENANTS` (from your environment) |
| Zip deploy of the committed repository | `experiment.sh` | Built on the server (Oryx) from `requirements.txt` |
| Entra app registration, "any organisational directory", ID tokens on, delegated Graph `openid`, `profile`, `email` only, admin consent | `app-registration.sh` | Free. The script checks the three permission IDs against Microsoft Graph and checks afterwards that nothing else (such as `User.Read`) is present |
| Client secret (one year) in the setting `MICROSOFT_PROVIDER_AUTHENTICATION_SECRET` | `app-registration.sh` | Free. `--key-vault <name>` stores it in Key Vault and points the setting at it instead |
| `authsettingsV2` | `experiment.sh` | Microsoft provider, `organizations` issuer (or `common`), redirect to login except `/healthz`, token store on, no allowed-tenants setting, login parameter `scope=openid profile email` |

`uvicorn-worker` is pinned in `requirements.txt` because `uvicorn.workers` is deprecated in the pinned uvicorn.

`PORTAL_EXPERIMENT=1` makes the bare app show the claim types it received (never values) and enables `/experiment/principal`, which returns the signed-in person's own raw header so a fixture can be made. It is set only here, never on the real environments.

## Cost at list price

From Microsoft's public retail price list for UK South on 25 November 2026, in GBP.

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
3. **Unauthenticated page redirects.** `curl -s -o /dev/null -w '%{http_code}\n' https://HOST/` prints `302`.
4. **Home tenant sign-in.** Sign in at `https://HOST/` as a home-tenant account. The page shows the tenant label, masked object ID, first name, "Tenant allowed: yes" and the list of claim types. Look for the mapped and short names of tenant ID and object ID.
5. **Second tenant.** Sign in from the rehearsal tenant with a native user. Expected: signed in, "Tenant allowed: no" unless its ID is on the list. If the platform rejects the token on issuer, run step 4 of "Order" (switch to `common`) and try again. Record which issuer worked. If it still fails after two hours, stop and tell G.
6. **login_hint.** `curl -s -o /dev/null -D - 'https://HOST/.auth/login/aad?login_hint=demo.user%40example.invalid' | tr -d '\r' | grep -i '^location:' | grep -o 'login_hint=[^&]*'` shows whether the platform passes it on. Then open the same address in a private window: is the username box pre-filled? If so the format for the QR code is `https://HOST/.auth/login/aad?login_hint=<url-encoded user name>`. It only pre-fills; the passcode is still typed.
7. **Capture a header.** While signed in, open `https://HOST/experiment/principal`, copy the text, then on the Mac:
   `pbpaste | python3 infra/redact_principal.py > tests/fixtures/principal_captured.json`
   The helper replaces every UUID, name, email and opaque value with invented ones, keeps claim types and structure, and lists on stderr which claim types it replaced. Read the file before committing it. The tests pick up every `tests/fixtures/principal_*.json` with no code change.
8. **Permissions.** `az ad app show --id <client id> --query "requiredResourceAccess[].resourceAccess[].id"` lists three IDs only. (`app-registration.sh` checks this itself.)

## Not verified until the real run

- Whether `organizations/v2.0` accepts tokens from other tenants, and whether `excludedPaths` matches `/healthz/`.
- That App Service finds the gunicorn start command's packages after the server-side build (the documented behaviour; untested here).
- That `az ad app permission admin-consent` succeeds on the first try (the script retries six times, ten seconds apart).
