#!/usr/bin/env bash
# Deploys the commit at HEAD of a clean main to test or prod from this Mac: migrates and build-checks the database, checks sign-in, uploads the zip, sets APP_VERSION and smoke tests.
# Run by hand after ./check.sh passes: test first, then prod, which refuses unless test already reports the same commit. Usage: deploy.sh [--dry-run] <test|prod>
# Without it a deployment would be a dozen hand-typed az commands, and a forgotten firewall rule or a site with sign-in off could go unnoticed.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
# shellcheck source=lib.sh
source "$HERE/lib.sh"

PYTHON="${PYTHON:-$ROOT/.venv/bin/python}"
# Its own rule name, so a database-command.sh run at the same time keeps its rule.
TEMP_RULE_NAME="$DEPLOY_RULE_NAME"
# The lock lives in the clone's git folder, shared by every shell and worktree of it ($TMPDIR differs per session here).
LOCK_DIR="$(git -C "$ROOT" rev-parse --path-format=absolute --git-common-dir)/portal-deploy.lock"
LOCK_HELD=0

usage() {
  cat <<'USAGE'
Usage: PORTAL_PREFIX=<prefix> deploy.sh [--dry-run] <test|prod>

Run ./check.sh first and deploy only a commit it passed. This script does not run the suite (it takes about
seven minutes), but it refuses a checkout with uncommitted or untracked changes and any branch other than main.

For the environment named, in this order:
  1. open a temporary database firewall rule for this machine, wait for it, migrate forward as portal_owner,
     run python -m checks.build_check on the migrated database, and close the rule (always, also on failure)
  2. check that platform sign-in is on and required; nothing is uploaded otherwise
  3. build the zip with infra/build-zip.sh and upload it with az webapp deploy
  4. set APP_VERSION to the 7-character commit, only after the upload
  5. smoke test: wait until /healthz reports this commit with the documented body, and / redirects to sign-in
prod refuses to start unless the test site's /healthz already reports the same commit.

  PORTAL_PREFIX  the prefix environments.sh was run with (required for a real run)
  PYTHON         the project's Python with requirements.txt installed (default: .venv/bin/python)
  --dry-run      print the steps without contacting Azure or changing anything

Needs az signed in with rights on the resource group (web app, database firewall, Key Vault secret
'<env>-owner-url'), and curl, jq, git, zip. The owner connection string is read from the Key Vault at run time and
is never printed or given to the app. No step prints an account, tenant, subscription, address or connection string.
PORTAL_ALLOWED_TENANTS is never set here. One deployment at a time: a lock in the clone's .git folder stops a second run.
USAGE
  exit 2
}

ENVIRONMENT=""
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY_RUN=1 ;;
    -h | --help) usage ;;
    -*) fail "Unknown option $1" ;;
    *) [ -z "$ENVIRONMENT" ] || usage; ENVIRONMENT="$1" ;;
  esac
  shift
done
[ -n "$ENVIRONMENT" ] || usage
check_environment_name "$ENVIRONMENT"

# Only a committed, clean main is deployed, so what is uploaded is exactly the commit it reports.
need_tool git
[ "$(git -C "$ROOT" symbolic-ref --quiet --short HEAD || true)" = main ] || fail "Deploy from main only. Check out main and run this again."
[ -z "$(git -C "$ROOT" status --porcelain)" ] || fail "The checkout has uncommitted or untracked changes. Commit or remove them, run ./check.sh, then run this again."
COMMIT="$(git -C "$ROOT" rev-parse --short=7 HEAD)"

# A dry run may use a stand-in prefix; a real run must be told which environments to touch.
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
TEST_HOST="$(app_name_for test).azurewebsites.net"
BROWSER='Mozilla/5.0 (smoke test)'

release_lock() {
  if [ "$LOCK_HELD" = 1 ]; then rm -rf "$LOCK_DIR"; LOCK_HELD=0; fi
}
# The rule is closed however the script ends: a failed step, an error, or Ctrl-C.
trap 'remove_temporary_firewall_rule || true; release_lock; rm -rf "$WORKDIR"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM HUP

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

# Prod gets only what test already runs.
check_test_runs_this_commit() {
  [ "$ENVIRONMENT" = prod ] || return 0
  note "Check: the test site reports commit ${COMMIT}"
  if [ "$DRY_RUN" = 1 ]; then
    printf 'DRY-RUN  %s\n' "(read the test site's /healthz; stop unless it answers 200, status ok and version ${COMMIT})"
    return 0
  fi
  local code seen
  code="$(fetch_health "$TEST_HOST" "$WORKDIR/test-health.json")"
  seen="$(jq -r '.version // "none"' "$WORKDIR/test-health.json" 2>/dev/null || echo unreadable)"
  if [ "$code" != 200 ] || [ "$seen" != "$COMMIT" ] || ! jq -e '.status == "ok"' "$WORKDIR/test-health.json" >/dev/null 2>&1; then
    fail "test is not healthy on commit ${COMMIT} (status ${code}, version ${seen}). Run infra/deploy.sh test first."
  fi
  note "   test reports ${COMMIT} and status ok."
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
    cd "$ROOT"
    if [ "$DRY_RUN" = 1 ]; then
      printf 'DRY-RUN  %s\n' "$(show_command "$PYTHON" -m app.cli migrate)"
      printf 'DRY-RUN  %s\n' "$(show_command "$PYTHON" -m checks.build_check)"
    else
      note "   Migrate (forward only)"
      "$PYTHON" -m app.cli migrate 2> >(hide_ids >&2)
      note "   Build check on the migrated database"
      "$PYTHON" -m checks.build_check 2> >(hide_ids >&2)
    fi
  )
  note "   Close the temporary firewall rule"
  close_database_for_this_machine "$SERVER"
}

# Platform sign-in answers ahead of the app, so this works on the running site before anything new is uploaded.
# If sign-in were off, the new code would trust a sign-in header anyone can send; nothing is uploaded then.
check_sign_in_is_on() {
  note "2. Check sign-in is on before uploading"
  if [ "$DRY_RUN" = 1 ]; then
    printf 'DRY-RUN  %s\n' "(GET / on the ${ENVIRONMENT} site as a browser; it must redirect to Microsoft sign-in. If the site answers 5xx or nothing, read authsettingsV2 instead: on, required, RedirectToLoginPage)"
    return 0
  fi
  local code="000" location="" attempt auth
  # The platform redirects browsers to sign-in and answers 401 to anything else, so look like a browser.
  # A restarting site answers 5xx or nothing for a minute or two: wait for a real answer, then judge it.
  for attempt in $(seq 1 12); do
    read -r code location < <(curl -s -o /dev/null -w '%{http_code} %{redirect_url}\n' --max-time 20 --user-agent "$BROWSER" "https://${HOST}/" || true)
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
    301 | 302 | 303 | 307 | 308)
      redirects_to_sign_in "$location" || fail "/ redirected, but not to the sign-in page. Nothing was uploaded."
      note "   /: redirects to sign-in when unauthenticated." ;;
    *) fail "/ did not redirect an unauthenticated visitor (status ${code}). Run infra/sign-in.sh first; nothing was uploaded." ;;
  esac
}

# With one provider configured the platform sends browsers straight to Microsoft's authorise page, with this app's callback as the return address.
redirects_to_sign_in() {
  [[ "$1" == *"/.auth/login/"* || ( "$1" == "https://login.microsoftonline.com/"*"/oauth2/v2.0/authorize?"* && "$1" == *"redirect_uri=https%3A%2F%2F${HOST}%2F.auth%2Flogin%2Faad%2Fcallback"* ) ]]
}

upload() {
  # The packages are installed here, for Linux and Python 3.13, and shipped inside the zip. The web app is set not to
  # build (SCM_DO_BUILD_DURING_DEPLOYMENT and ENABLE_ORYX_BUILD off), so the upload is quick and nothing is installed on the server.
  note "3. Build the zip (committed files plus the Python packages) and upload it"
  if [ "$DRY_RUN" = 1 ]; then
    printf 'DRY-RUN  %s\n' "infra/build-zip.sh <temporary folder>/site.zip"
  else
    "$HERE/build-zip.sh" "$WORKDIR/site.zip"
  fi
  run az webapp deploy --resource-group "$PORTAL_RG" --name "$APP" --src-path "$WORKDIR/site.zip" --type zip --restart true --output none
  # Set only after the new files are in place: changing a setting restarts the app, so any process that reports
  # this version started after the upload and runs the new code. Set before, the old code could report it.
  note "4. Set the version shown in the footer and in /healthz to ${COMMIT}"
  run az webapp config appsettings set --resource-group "$PORTAL_RG" --name "$APP" --settings "APP_VERSION=${COMMIT}" --output none
}

smoke_test() {
  note "5. Smoke test"
  if [ "$DRY_RUN" = 1 ]; then
    printf 'DRY-RUN  %s\n' "(poll /healthz on the ${ENVIRONMENT} site for up to ten minutes until it reports ${COMMIT}; then status ok, numeric sync_age_s, and / redirects to sign-in)"
    return 0
  fi
  local code="000" seen="none" location="" health="$WORKDIR/health.json"
  # Wait until /healthz reports this commit, not merely until it first answers: during the restarts the
  # previous process can still answer 200. Up to ten minutes.
  for _ in $(seq 1 60); do
    code="$(fetch_health "$HOST" "$health")"
    if [ "$code" = 200 ]; then
      seen="$(jq -r '.version // "none"' "$health" 2>/dev/null || echo unreadable)"
      [ "$seen" = "$COMMIT" ] && break
    fi
    sleep 10
  done
  [ "$code" = 200 ] && [ "$seen" = "$COMMIT" ] \
    || fail "/healthz never reported version ${COMMIT} (last status ${code}, last version ${seen})."
  jq -e --arg v "$COMMIT" '.status == "ok" and (.sync_age_s | type == "number") and .version == $v' "$health" >/dev/null \
    || fail "/healthz reports ${COMMIT} but its body is not the documented one."
  note "   /healthz: 200 from version ${COMMIT} with the documented body."
  read -r code location < <(curl -s -o /dev/null -w '%{http_code} %{redirect_url}\n' --max-time 20 --user-agent "$BROWSER" "https://${HOST}/" || true)
  case "$code" in
    301 | 302 | 303 | 307 | 308) ;;
    *) fail "/ did not redirect an unauthenticated visitor (status ${code})." ;;
  esac
  redirects_to_sign_in "$location" || fail "/ redirected, but not to the sign-in page."
  note "   /: redirects to sign-in when unauthenticated."
}

note "=== Deploy commit ${COMMIT} to ${ENVIRONMENT} ==="
take_lock
check_test_runs_this_commit
migrate_and_check_database
check_sign_in_is_on
upload
smoke_test

note ""
if [ "$DRY_RUN" = 1 ]; then
  note "Dry run: nothing was run, nothing was changed. A real run would leave commit ${COMMIT} live on ${ENVIRONMENT}."
else
  note "Commit ${COMMIT} is now live on ${ENVIRONMENT}."
fi
