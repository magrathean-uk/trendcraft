#!/usr/bin/env bash
# Deploys the commit at HEAD of a clean main to production from this Mac: pins that commit, exports its files, migrates and build-checks the database from them, checks sign-in, uploads the zip (which names its commit) so the web root holds only it, and runs the post-deployment check against that commit.
# Run by hand after ./check.sh passes on the commit, naming that commit with --checked-commit. Usage: deploy.sh [--dry-run] [--stop-app | --recover-stopped] --checked-commit FULL_SHA prod
# Without it a deployment would be a dozen hand-typed az commands, and a forgotten firewall rule or a site with sign-in off could go unnoticed.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
# shellcheck source-path=SCRIPTDIR source=lib.sh
source "$HERE/lib.sh"

PYTHON="${PYTHON:-$ROOT/.venv/bin/python}"
# Its own rule name, so a database-command.sh run at the same time keeps its rule.
TEMP_RULE_NAME="$DEPLOY_RULE_NAME"
# The lock lives in the clone's git folder, shared by every shell and worktree of it ($TMPDIR differs per session here).
LOCK_DIR="$(git -C "$ROOT" rev-parse --path-format=absolute --git-common-dir)/portal-deploy.lock"
LOCK_HELD=0
STOP_APP=0
RECOVER_STOPPED=0
CHECKED_COMMIT=""
CHECKED_COMMIT_GIVEN=0
# With --stop-app: running, stopped (the old schema is still in place, so the old code may run again) or migrated
# (the database has the new schema; the old code must not run against it).
APP_STATE=running

usage() {
  cat <<'USAGE'
Usage: PORTAL_PREFIX=<prefix> deploy.sh [--dry-run] [--stop-app | --recover-stopped] --checked-commit FULL_SHA prod

Run ./check.sh first and deploy only a commit it passed. This script does not run the suite (it takes about
seven minutes), but a real run refuses a checkout with uncommitted or untracked changes and any branch other
than main. A dry run works in any checkout and says what a real run would refuse.

--checked-commit FULL_SHA states that you ran and passed the whole ./check.sh on exactly this commit. A real run
needs it. It must be the full 40-character SHA of the commit pinned at the start, and is compared before any Azure
call. A dry run may leave it out.

The full commit is pinned once at the start and its files are exported with git archive into a temporary
folder; the migration, the build check and the zip all come from that folder, so a main that moves while this
runs cannot change what is shipped. On production, in this order:
  1. open a temporary database firewall rule for this machine, wait for it, migrate forward as portal_owner,
     run python -m checks.build_check on the migrated database, and close the rule (always, also on failure;
     if it cannot be confirmed closed, the last line printed says so and how to close it)
  2. check that platform sign-in is on and required; nothing is uploaded otherwise
  3. build the zip with infra/build-zip.sh from the exported files (plus the packages and build-commit.txt,
     which holds the full commit) and upload it with az webapp deploy --clean true, which removes every file
     in the web root that is not in the zip
  4. check the server-side build is still off (SCM_DO_BUILD_DURING_DEPLOYMENT and ENABLE_ORYX_BUILD false);
     a server-built copy (oryx-manifest.toml in the web root) makes App Service ignore the uploaded files
  5. post-deployment check: wait until /healthz reports this commit, which the running code reads from its own
     build-commit.txt (no setting can supply it), then check status ok, a numeric sync_age_s, the version,
     and that /orders requires sign-in

With --stop-app, for a release whose schema change the running code cannot live with (see infra/README.md,
"Deploying a schema change"): sign-in is checked first, while the site still runs; then the web app is stopped
before the migration, the zip is uploaded without a restart (tried up to three times, 30 seconds apart, as the
deployment service restarts after a stop), the web app is started, and the same build configuration check and post-deployment verification
follow. If migration fails, the old code restarts only when before and after ledger reads prove no migration
committed; otherwise the app stays stopped.
Use --recover-stopped to retry a stopped app: verify platform configuration and the owner secret reference,
migrate and upload while stopped, then start and check the new code and sign-in. A failed check stops it again.

  PORTAL_PREFIX  the prefix environments.sh was run with (required for a real run)
  PYTHON         the project's Python with requirements.txt installed (default: .venv/bin/python)
  --dry-run      print the steps without contacting Azure or changing anything
  --stop-app     stop a running app across the migration and upload
  --recover-stopped  retry a stopped app without starting its previous code
  --checked-commit FULL_SHA  ./check.sh passed on this exact commit (required for a real run)

Needs az signed in with rights on the resource group (web app, database firewall, Key Vault secret
'prod-owner-url'), and curl, jq, git, zip. The owner connection string is read from the Key Vault at run time and
is never printed or given to the app. No step prints an account, tenant, subscription, address or connection string.
PORTAL_ALLOWED_TENANTS is never set here. One deployment at a time: a lock in the clone's .git folder stops a second run.
USAGE
  exit 2
}

GIVEN_ENVIRONMENT=""
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY_RUN=1 ;;
    --stop-app) [ "$RECOVER_STOPPED" = 0 ] || fail "Use either --stop-app or --recover-stopped, not both."; STOP_APP=1 ;;
    --recover-stopped) [ "$STOP_APP" = 0 ] || fail "Use either --stop-app or --recover-stopped, not both."; STOP_APP=1; RECOVER_STOPPED=1 ;;
    --checked-commit)
      [ $# -ge 2 ] || fail "--checked-commit needs the full commit SHA."
      [ "$CHECKED_COMMIT_GIVEN" = 0 ] || fail "Give --checked-commit once."
      CHECKED_COMMIT_GIVEN=1; CHECKED_COMMIT="$2"; shift ;;
    --checked-commit=*)
      [ "$CHECKED_COMMIT_GIVEN" = 0 ] || fail "Give --checked-commit once."
      CHECKED_COMMIT_GIVEN=1; CHECKED_COMMIT="${1#--checked-commit=}" ;;
    -h | --help) usage ;;
    -*) fail "Unknown option $1" ;;
    *) [ -z "$GIVEN_ENVIRONMENT" ] || usage; GIVEN_ENVIRONMENT="$1" ;;
  esac
  shift
done
[ -n "$GIVEN_ENVIRONMENT" ] || usage
check_environment_name "$GIVEN_ENVIRONMENT"
note "Deploy to ${ENVIRONMENT}: ./check.sh must have passed on this commit. This script does not run it."

# The commit is pinned here, once; everything later (files, migration, zip, build-commit.txt, post-deployment check) uses it.
need_tool git
SHA="$(git -C "$ROOT" rev-parse --verify 'HEAD^{commit}')"
COMMIT="${SHA:0:7}"
# The user names the commit ./check.sh passed. Decided here, before any Azure call.
[ "$DRY_RUN" = 1 ] || [ "$CHECKED_COMMIT_GIVEN" = 1 ] || fail "A real run needs --checked-commit FULL_SHA: the full commit ./check.sh passed (git rev-parse HEAD)."
if [ "$CHECKED_COMMIT_GIVEN" = 1 ]; then
  [[ "$CHECKED_COMMIT" =~ ^[0-9a-f]{40}$ ]] || fail "--checked-commit needs the full 40-character lower-case commit SHA."
  [ "$CHECKED_COMMIT" = "$SHA" ] || fail "--checked-commit is not the commit being deployed (${COMMIT}). Run ./check.sh on the commit at HEAD and pass its full SHA."
fi
# Only a committed, clean main is deployed for real. A dry run changes nothing, so it runs in any checkout.
problem=""
# An unreadable status is a refusal, not a clean tree; --untracked-files=all overrides a configuration that hides them.
tree_status=""
if [ "$(git -C "$ROOT" symbolic-ref --quiet --short HEAD || true)" != main ]; then
  problem="Deploy from main only. Check out main and run this again."
elif ! tree_status="$(git -C "$ROOT" status --porcelain --untracked-files=all 2>/dev/null)"; then
  problem="Could not read the checkout's status (git status failed). Fix the checkout, run ./check.sh, then run this again."
elif [ -n "$tree_status" ]; then
  problem="The checkout has uncommitted or untracked changes. Commit or remove them, run ./check.sh, then run this again."
fi
if [ -n "$problem" ]; then
  [ "$DRY_RUN" = 1 ] || fail "$problem"
  note "(Dry run in a checkout a real run would refuse: ${problem})"
fi
TREE="$WORKDIR/tree"

# A dry run may use a stand-in prefix; a real run must be told which prefix to touch.
if [ -z "${PORTAL_PREFIX:-}" ]; then
  [ "$DRY_RUN" = 1 ] || fail "Set PORTAL_PREFIX to the prefix environments.sh was run with."
  PORTAL_PREFIX="example"
fi
check_prefix "$PORTAL_PREFIX"
set_environment_names "$PORTAL_PREFIX"

need_tool az
need_tool curl
need_tool jq
need_tool zip
need_az_login
if [ "$DRY_RUN" = 0 ]; then
  "$PYTHON" -c 'import psycopg' 2>/dev/null || fail "PYTHON must be the project's Python with requirements.txt installed (run ./check.sh once to make .venv)."
fi

APP="$(app_name_for "$ENVIRONMENT")"
SERVER="$(server_name_for "$ENVIRONMENT")"
HOST="${APP}.azurewebsites.net"
BROWSER='Mozilla/5.0 (post-deployment check)'

# The flag is cleared only once the lock is really gone; a failed removal is reported by the caller.
release_lock() {
  if [ "$LOCK_HELD" = 1 ]; then
    rm -rf "$LOCK_DIR" || return 1
    LOCK_HELD=0
  fi
}
# The rule is closed however the script ends: a failed step, an error, or Ctrl-C. Its cleanup runs last of the
# noisy steps, so a warning that it may still be open is the last line printed. The lock is held until that cleanup
# has finished (release_lock is quiet), so a retry cannot start and open a rule this run is still about to delete.
# Each step is allowed to fail without stopping the ones after it (an exit trap runs under set -e): a scratch folder that
# cannot be removed must not leave the database firewall rule open or the lock held. If the lock cannot be removed the
# script says so and exits non-zero, even when the deployment itself succeeded.
exit_cleanup() {
  local status=$?
  app_cleanup_on_exit || true
  rm -rf "$WORKDIR" || true
  firewall_rule_cleanup_on_exit || true
  if ! release_lock; then
    printf '%s\n' "The deployment lock could not be removed. If no deployment is running, remove the folder ${LOCK_DIR} before the next run." >&2
    [ "$status" != 0 ] || status=1
  fi
  exit "$status"
}
trap exit_cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM HUP

# Previous code can restart before migration or after a failed migration only if the ledger is proven unchanged.
# Otherwise keep or return the app to stopped until a new upload and its checks succeed.
app_cleanup_on_exit() {
  [ "$DRY_RUN" = 0 ] || return 0
  [ "$APP_STATE" != stopped ] || [ ! -f "$WORKDIR/migrated" ] || APP_STATE=migrated
  case "$APP_STATE" in
    stopped)
      if az webapp start --resource-group "$PORTAL_RG" --name "$APP" --output none 2> >(redact >&2); then
        note "Migration had not started or the migration ledger proved unchanged: the web app on ${ENVIRONMENT} was started again on its previous code."
      else
        note "WARNING: the web app on ${ENVIRONMENT} is stopped and could not be started again. The database is unchanged; start it with: az webapp start --resource-group <resource group> --name <app>"
      fi ;;
    migrated)
      if [ -f "$WORKDIR/start-attempted" ] && ! az webapp stop --resource-group "$PORTAL_RG" --name "$APP" --output none 2> >(redact >&2); then
        note "WARNING: could not confirm the web app on ${ENVIRONMENT} is stopped; stop it before recovery."
      fi
      note "WARNING: the web app on ${ENVIRONMENT} must remain stopped: the schema or uploaded code may have changed. Fix the problem and retry with --recover-stopped, or roll back as infra/README.md says under \"Deploying a schema change\"." ;;
  esac
}

stop_app() {
  [ "$STOP_APP" = 1 ] || return 0
  note "   Stop the web app on ${ENVIRONMENT} until the new code is uploaded (--stop-app)"
  local prior_state
  local dry_state=Running
  [ "$RECOVER_STOPPED" = 0 ] || dry_state=Stopped
  capture prior_state "$dry_state" az webapp show --resource-group "$PORTAL_RG" --name "$APP" --query state --output tsv
  if [ "$RECOVER_STOPPED" = 1 ]; then
    [ "$prior_state" = Stopped ] || fail "--recover-stopped requires a stopped web app."
    [ "$DRY_RUN" = 1 ] || APP_STATE=migrated
    return 0
  fi
  [ "$prior_state" = Running ] || fail "The web app is not running. Use --recover-stopped for a stopped app."
  # Azure can apply the stop before reporting an error. Arm recovery only for an app that was running.
  if [ "$DRY_RUN" = 0 ] && [ "$prior_state" = Running ]; then APP_STATE=stopped; fi
  run az webapp stop --resource-group "$PORTAL_RG" --name "$APP" --output none
  [ "$DRY_RUN" = 1 ] || APP_STATE=stopped
}

start_app() {
  [ "$STOP_APP" = 1 ] || return 0
  note "   Start the web app on ${ENVIRONMENT} with the new code"
  [ "$DRY_RUN" = 1 ] || touch "$WORKDIR/start-attempted"
  run az webapp start --resource-group "$PORTAL_RG" --name "$APP" --output none
  # Keep cleanup armed until both the version and sign-in checks pass.
}

# mkdir either creates the folder or fails, so two runs cannot both get past here.
take_lock() {
  if [ "$DRY_RUN" = 1 ]; then
    printf 'DRY-RUN  %s\n' "(take the deployment lock in .git; stop if another deployment holds it)"
    return 0
  fi
  if ! mkdir "$LOCK_DIR" 2>/dev/null; then
    local holder
    holder="$(cat "$LOCK_DIR/pid" 2>/dev/null || true)"
    if [ -n "$holder" ] && kill -0 "$holder" 2>/dev/null; then
      fail "Another deployment is running (process ${holder}). Wait for it to finish."
    fi
    fail "A deployment lock was left at ${LOCK_DIR} by a run that has ended. If no deployment is running, remove that folder and run this again."
  fi
  LOCK_HELD=1
  printf '%s\n' "$$" >"$LOCK_DIR/pid"
}

# Reads one site's /healthz into a file. Prints the status code; 000 when nothing answered.
fetch_health() {
  curl -s -o "$2" -w '%{http_code}' --max-time 20 "https://$1/healthz" || true
}

# The pinned commit's files, from git's object store: later commits to main cannot reach this folder.
export_pinned_tree() {
  note "   Export the files of commit ${COMMIT} into a temporary folder"
  if [ "$DRY_RUN" = 1 ]; then
    printf 'DRY-RUN  %s\n' "git archive ${SHA} | tar -x -C <temporary folder>/tree"
    return 0
  fi
  mkdir "$TREE"
  git -C "$ROOT" archive --format=tar "$SHA" | tar -x -C "$TREE" || fail "Could not export commit ${COMMIT}."
}

# The post-deployment check. /healthz must answer 200 with status ok, a numeric sync_age_s and this
# commit's version, and /orders must require sign-in for an unauthenticated browser. On failure DEPLOYMENT_CHECK_FAILURE says why
# (never the host) and it returns 1.
DEPLOYMENT_CHECK_FAILURE=""
site_passes_post_deployment_check() {
  local health="$WORKDIR/deployment-health.json" code location=""
  code="$(fetch_health "$HOST" "$health")"
  if [ "$code" != 200 ]; then
    DEPLOYMENT_CHECK_FAILURE="/healthz answered status ${code}"
    return 1
  fi
  if ! jq -e --arg v "$COMMIT" '.status == "ok" and (.sync_age_s | type == "number") and .version == $v' "$health" >/dev/null 2>&1; then
    DEPLOYMENT_CHECK_FAILURE="/healthz did not report status ok, a numeric sync_age_s and version ${COMMIT} (it reported version $(jq -r '.version // "none"' "$health" 2>/dev/null | tr -cd 'A-Za-z0-9._-' | cut -c1-40))"
    return 1
  fi
  read -r code location < <(curl -s -o /dev/null -D "$WORKDIR/order-headers" -w '%{http_code} %{redirect_url}\n' --max-time 20 --user-agent "$BROWSER" "https://${HOST}/orders" || true) || true
  case "$code" in
    401)
      if has_owner_auth_marker "$WORKDIR/order-headers" && owner_auth_platform_ready "$APP"; then return 0; fi
      DEPLOYMENT_CHECK_FAILURE="/orders returned 401 without a verified portal sign-in boundary"
      return 1
      ;;
    301 | 302 | 303 | 307 | 308) ;;
    *)
      DEPLOYMENT_CHECK_FAILURE="/orders did not redirect an unauthenticated visitor (status ${code:-none})"
      return 1
      ;;
  esac
  if ! redirects_to_sign_in "$HOST" "$location"; then
    DEPLOYMENT_CHECK_FAILURE="/orders redirected, but not to the sign-in page"
    return 1
  fi
}

# The user's statement that ./check.sh passed on this commit; it is the only gate before production.
note_checked_commit() {
  if [ "$CHECKED_COMMIT_GIVEN" = 1 ]; then
    note "Check: ./check.sh was run and passed on commit ${COMMIT} (--checked-commit)."
  else
    note "Check: no --checked-commit given; a real run needs one."
  fi
}

# Read the complete ledger without printing connection details or database errors. A missing table is unknown.
read_migration_ledger() {
  "$PYTHON" -c 'import json, os, psycopg
with psycopg.connect(os.environ["OWNER_DATABASE_URL"], connect_timeout=5, options="-c statement_timeout=5000") as conn:
    rows = conn.execute("SELECT filename, applied_at::text FROM public.schema_migrations ORDER BY filename").fetchall()
    print(json.dumps(rows, ensure_ascii=True, separators=(",", ":")))' >"$1" 2>/dev/null
}

migrate_and_check_database() {
  note "1. Database: migrate ${ENVIRONMENT} as portal_owner and run the build check on it"
  note "   Open the ${ENVIRONMENT} database firewall for this machine (temporary rule)"
  open_database_for_this_machine "$SERVER"
  note "   Read the portal_owner connection string from the vault (not shown)"
  capture OWNER_URL "postgresql://portal_owner:password@host:5432/portal" \
    az keyvault secret show --vault-name "$PORTAL_VAULT" --name "${ENVIRONMENT}-owner-url" --query value --output tsv
  (
    # Only this subshell holds the owner string, in its environment, never on a command line.
    export OWNER_DATABASE_URL="$OWNER_URL"
    wait_for_database "$OWNER_URL"
    if [ "$DRY_RUN" = 1 ]; then
      printf 'DRY-RUN  %s\n' "(in <temporary folder>/tree) $(show_command "$PYTHON" -m app.cli migrate)"
      printf 'DRY-RUN  %s\n' "(in <temporary folder>/tree) $(show_command "$PYTHON" -m checks.build_check)"
    else
      # From the exported files; no .pyc is written there, so the zip built from them later holds none.
      cd "$TREE"
      export PYTHONDONTWRITEBYTECODE=1
      note "   Migrate (forward only)"
      # Recovery cannot assume its stopped code fits, even if this run changes nothing.
      if [ "$STOP_APP" = 1 ]; then
        read_migration_ledger "$WORKDIR/ledger-before" || rm -f "$WORKDIR/ledger-before"
      fi
      [ "$STOP_APP" = 0 ] || touch "$WORKDIR/migrated"
      if "$PYTHON" -m app.cli migrate >"$WORKDIR/migration-output" 2>&1; then
        redact <"$WORKDIR/migration-output"
      else
        redact <"$WORKDIR/migration-output" >&2
        if [ "$STOP_APP" = 1 ] && read_migration_ledger "$WORKDIR/ledger-after" \
          && [ "$RECOVER_STOPPED" = 0 ] && [ -f "$WORKDIR/ledger-before" ] \
          && cmp -s "$WORKDIR/ledger-before" "$WORKDIR/ledger-after"; then
          rm -f "$WORKDIR/migrated"
        fi
        fail "The migration failed (its output is above, with names, hosts and addresses hidden)."
      fi
      touch "$WORKDIR/migrated"
      note "   Build check on the migrated database"
      run_redacted "The build check" "$PYTHON" -m checks.build_check
    fi
  )
  note "   Close the temporary firewall rule"
  close_database_for_this_machine "$SERVER"
}

# Before uploading, check that either the platform or the owner-enabled app rejects an unauthenticated request.
# The owner-enabled path also verifies that the platform and secret reference are ready.
check_sign_in_is_on() {
  note "2. Check sign-in is on before uploading"
  if [ "$DRY_RUN" = 1 ]; then
    printf 'DRY-RUN  %s\n' "(GET /orders on the ${ENVIRONMENT} site as a browser; it must require sign-in. If the site answers 5xx or nothing, read authsettingsV2 instead: on, required, RedirectToLoginPage)"
    return 0
  fi
  local code="000" location="" attempt auth
  # The platform redirects browsers to sign-in and answers 401 to anything else, so look like a browser.
  # A restarting site answers 5xx or nothing for a minute or two: wait for a real answer, then judge it.
  for attempt in $(seq 1 12); do
    read -r code location < <(curl -s -o /dev/null -D "$WORKDIR/order-headers" -w '%{http_code} %{redirect_url}\n' --max-time 20 --user-agent "$BROWSER" "https://${HOST}/orders" || true)
    case "$code" in 000 | 5??) note "   The site is not answering yet (attempt ${attempt} of 12)"; sleep 15 ;; *) break ;; esac
  done
  # A site whose app cannot start (a first deploy, or a broken one) answers 5xx before sign-in runs. Then read the
  # sign-in settings from Azure instead: on, required, and redirecting to the login page, or nothing is uploaded.
  case "$code" in
    000 | 5??)
      capture auth "" az rest --method get --output tsv \
        --url "https://management.azure.com/subscriptions/{subscriptionId}/resourceGroups/${PORTAL_RG}/providers/Microsoft.Web/sites/${APP}/config/authsettingsV2?api-version=2022-03-01" \
        --query "[properties.platform.enabled, properties.globalValidation.requireAuthentication, properties.globalValidation.unauthenticatedClientAction]"
      auth="$(printf '%s' "$auth" | tr '\t\n' '  ')"
      case "$auth" in
        "True True RedirectToLoginPage"* | "true true RedirectToLoginPage"*) ;;
        *) fail "The site is not answering and its sign-in settings are not on and required. Nothing was uploaded." ;;
      esac
      note "   The site is not answering (status ${code}); its sign-in settings are on, required and redirect to sign-in." ;;
    401)
      if ! has_owner_auth_marker "$WORKDIR/order-headers" || ! owner_auth_platform_ready "$APP"; then
        fail "/orders returned 401 without a verified portal sign-in boundary. Nothing was uploaded."
      fi
      note "   /orders: the portal requires sign-in." ;;
    301 | 302 | 303 | 307 | 308)
      redirects_to_sign_in "$HOST" "$location" || fail "/orders redirected, but not to the sign-in page. Nothing was uploaded."
      note "   /orders: redirects to sign-in when unauthenticated." ;;
    *) fail "/orders did not redirect an unauthenticated visitor (status ${code}). Run infra/sign-in.sh first; nothing was uploaded." ;;
  esac
}

# A stopped app cannot prove its own boundary; only platform-enforced sign-in is independently sufficient.
platform_sign_in_required() {
  local auth
  auth="$(az rest --method get --output tsv \
    --url "https://management.azure.com/subscriptions/{subscriptionId}/resourceGroups/${PORTAL_RG}/providers/Microsoft.Web/sites/${APP}/config/authsettingsV2?api-version=2022-03-01" \
    --query "[properties.platform.enabled, properties.globalValidation.requireAuthentication, properties.globalValidation.unauthenticatedClientAction]" 2>/dev/null)" || return 1
  auth="$(printf '%s' "$auth" | tr '\t\n' '  ')"
  case "$auth" in "True True RedirectToLoginPage" | "true true RedirectToLoginPage") return 0 ;; *) return 1 ;; esac
}

# The owner-access app returns this header only when it refuses an unauthenticated request.
has_owner_auth_marker() {
  [ -f "$1" ] && tr -d '\r' <"$1" | grep -Fxiq 'X-Portal-Authentication: sign-in-required'
}

# In owner mode the platform must still validate and inject Microsoft identity, and the app must have
# its own resolved secret. A 401 marker alone cannot establish that the authentication platform is on.
owner_auth_platform_ready() {
  local app="$1" config reference expected resolved
  [ "$app" = "$(app_name_for "$ENVIRONMENT")" ] || return 1
  config="$(az rest --method get --output tsv \
    --url "https://management.azure.com/subscriptions/{subscriptionId}/resourceGroups/${PORTAL_RG}/providers/Microsoft.Web/sites/${app}/config/authsettingsV2?api-version=2022-03-01" \
    --query '[properties.platform.enabled, properties.globalValidation.requireAuthentication, properties.globalValidation.unauthenticatedClientAction, properties.identityProviders.azureActiveDirectory.enabled]' 2>/dev/null)" || return 1
  config="$(printf '%s' "$config" | tr '\t\n' '  ')"
  case "$config" in
    "True False AllowAnonymous True" | "true false AllowAnonymous true") ;;
    *) return 1 ;;
  esac
  expected="@Microsoft.KeyVault(VaultName=${PORTAL_VAULT};SecretName=${ENVIRONMENT}-owner-auth)"
  reference="$(az webapp config appsettings list --resource-group "$PORTAL_RG" --name "$app" \
    --query "[?name=='PORTAL_OWNER_AUTH'].value | [0]" --output tsv 2>/dev/null)" || return 1
  [ "$reference" = "$expected" ] || return 1
  resolved="$(az rest --method get --output tsv \
    --url "https://management.azure.com/subscriptions/{subscriptionId}/resourceGroups/${PORTAL_RG}/providers/Microsoft.Web/sites/${app}/config/configreferences/appsettings/PORTAL_OWNER_AUTH?api-version=2022-03-01" \
    --query properties.status 2>/dev/null)" || return 1
  [ "$resolved" = Resolved ]
}

# With one provider configured the platform sends browsers straight to Microsoft's authorise page, with this app's callback as the return address.
#   redirects_to_sign_in HOST LOCATION
redirects_to_sign_in() {
  [[ "$2" == *"/.auth/login/"* || ( "$2" == "https://login.microsoftonline.com/"*"/oauth2/v2.0/authorize?"* && "$2" == *"redirect_uri=https%3A%2F%2F${1}%2F.auth%2Flogin%2Faad%2Fcallback"* ) ]]
}

upload() {
  # The packages are installed here, for Linux and Python 3.13, and shipped inside the zip. The web app is set not to
  # build (SCM_DO_BUILD_DURING_DEPLOYMENT and ENABLE_ORYX_BUILD off), so the upload is quick and nothing is installed on the server.
  note "3. Build the zip (the exported files of ${COMMIT}, the Python packages and build-commit.txt) and upload it, emptying the web root first"
  if [ "$DRY_RUN" = 1 ]; then
    printf 'DRY-RUN  %s\n' "BUILD_COMMIT_SHA=${SHA} <temporary folder>/tree/infra/build-zip.sh <temporary folder>/site.zip <temporary folder>/tree"
  else
    BUILD_COMMIT_SHA="$SHA" "$TREE/infra/build-zip.sh" "$WORKDIR/site.zip" "$TREE"
  fi
  # --clean true empties the web root first, so it holds exactly the zip: no file deleted from the repository,
  # and no oryx-manifest.toml or output.tar.zst left by an old server-side build, survives the upload.
  if [ "$STOP_APP" = 0 ]; then
    run az webapp deploy --resource-group "$PORTAL_RG" --name "$APP" --src-path "$WORKDIR/site.zip" --type zip --clean true --restart true --output none
    return
  fi
  # The app is stopped and is started after this, so no restart. The deployment service restarts after a stop and
  # can refuse an upload meanwhile, so it is tried up to three times.
  local attempt
  for attempt in 1 2 3; do
    if run az webapp deploy --resource-group "$PORTAL_RG" --name "$APP" --src-path "$WORKDIR/site.zip" --type zip --clean true --restart false --track-status false --output none; then
      return 0
    fi
    [ "$attempt" = 3 ] || { note "   The upload was refused (attempt ${attempt} of 3); trying again in 30 seconds"; sleep 30; }
  done
  fail "The upload to ${ENVIRONMENT} failed three times."
}

# While oryx-manifest.toml sits in the web root, App Service unpacks the server-built output.tar.zst next to it
# and runs that instead of the uploaded files. The clean upload removes both; a server-side build switched back
# on would make them again on this upload, so stop here if either build setting is not false.
check_no_server_build() {
  note "4. Check the site does not build on the server (a server-built copy would run instead of the upload)"
  local settings values=()
  capture settings "false false" az webapp config appsettings list --resource-group "$PORTAL_RG" --name "$APP" \
    --query "[?name=='SCM_DO_BUILD_DURING_DEPLOYMENT' || name=='ENABLE_ORYX_BUILD'].value" --output tsv
  read -r -a values <<<"$(printf '%s' "$settings" | tr '[:upper:]\t\n' '[:lower:]  ')"
  if [ "${#values[@]}" != 2 ] || [ "${values[0]}" != false ] || [ "${values[1]}" != false ]; then
    fail "SCM_DO_BUILD_DURING_DEPLOYMENT and ENABLE_ORYX_BUILD must both be false on ${ENVIRONMENT}. With a server-side build on, App Service writes oryx-manifest.toml into the web root, and while that file is there it ignores the uploaded files and runs its own build. Run infra/environments.sh <prefix> to switch it off, then run this again (the clean upload removes the file)."
  fi
  note "   Server-side build is off."
}

verify_deployment() {
  note "5. Post-deployment check"
  if [ "$DRY_RUN" = 1 ]; then
    printf 'DRY-RUN  %s\n' "(poll /healthz on the ${ENVIRONMENT} site for up to ten minutes until its running code reports ${COMMIT} from build-commit.txt; then status ok, numeric sync_age_s, version, and /orders requires sign-in)"
    return 0
  fi
  local code="000" seen="none" health="$WORKDIR/health.json"
  # Wait until /healthz reports this commit, not merely until it first answers: during the restarts the
  # previous process can still answer 200. Up to ten minutes.
  for _ in $(seq 1 60); do
    code="$(fetch_health "$HOST" "$health")"
    if [ "$code" = 200 ]; then
      seen="$(jq -r '.version // "none"' "$health" 2>/dev/null | tr -cd 'A-Za-z0-9._-' | cut -c1-40)"
      [ "$seen" = "$COMMIT" ] && break
    fi
    sleep 10
  done
  # The version is read by the running code from its own build-commit.txt, so anything else means other code runs.
  [ "$code" = 200 ] && [ "$seen" = "$COMMIT" ] \
    || fail "/healthz never reported version ${COMMIT} (last status ${code}, last version ${seen:-none}). The version comes from build-commit.txt in the code that is running, so the site is not running the uploaded files. Most likely cause: oryx-manifest.toml in the web root (/home/site/wwwroot) makes App Service ignore the uploaded files and run an older server-built copy (output.tar.zst). Remove both files there (Kudu or SSH), restart the app and run this again."
  site_passes_post_deployment_check || fail "Post-deployment check on ${ENVIRONMENT}: ${DEPLOYMENT_CHECK_FAILURE}."
  note "   /healthz: 200 from the code of ${COMMIT} with status ok and a numeric sync_age_s; /orders requires sign-in."
}

note "=== Deploy commit ${COMMIT} to ${ENVIRONMENT} ==="
take_lock
export_pinned_tree
note_checked_commit
if [ "$STOP_APP" = 1 ]; then
  if [ "$RECOVER_STOPPED" = 1 ]; then
    stop_app
    if [ "$DRY_RUN" = 1 ]; then
      note "   Verify stopped app platform sign-in or owner-mode configuration and resolved secret reference"
    elif ! owner_auth_platform_ready "$APP" && ! platform_sign_in_required; then
      fail "Stopped app sign-in configuration is not ready. Nothing was uploaded."
    fi
  else
    check_sign_in_is_on
    stop_app
  fi
  migrate_and_check_database
  check_no_server_build
  upload
  start_app
else
  migrate_and_check_database
  check_sign_in_is_on
  upload
fi
check_no_server_build
verify_deployment
APP_STATE=running

note ""
if [ "$DRY_RUN" = 1 ]; then
  note "Dry run: nothing was run, nothing was changed. A real run would leave commit ${COMMIT} live on ${ENVIRONMENT}."
else
  note "Commit ${COMMIT} is now live on ${ENVIRONMENT}."
fi
