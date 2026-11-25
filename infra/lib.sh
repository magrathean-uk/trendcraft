# Shared helpers for the infra scripts: dry-run mode, quiet az calls, and hiding of IDs in any error text.
# Sourced by every script in this folder (app-registration, experiment, environments, sign-in, monitoring, github-setup, database-command, teardown, demo-accounts-cleanup); it is not run on its own.
# Without it each script would repeat this code, and one of them could forget to hide account or tenant IDs.

# shellcheck shell=bash
# shellcheck disable=SC2034

# Settings: error text only, no colour, no telemetry. Output formats are set per command.
export AZURE_CORE_ONLY_SHOW_ERRORS=true
export AZURE_CORE_COLLECT_TELEMETRY=false
export AZURE_CORE_NO_COLOR=true

DRY_RUN=0
UUID_REGEX='[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}'

# Files holding secrets are created private and removed when the script ends.
umask 077
WORKDIR="$(mktemp -d)"
trap 'rm -rf "$WORKDIR"' EXIT

note() { printf '%s\n' "$*"; }

fail() {
  printf 'ERROR: %s\n' "$*" >&2
  exit 1
}

# Replaces anything that looks like an account, tenant or subscription ID.
hide_ids() { sed -E "s/${UUID_REGEX}/<id-hidden>/g"; }

# Prints a command so it can be read and copied. It never holds a secret: secrets travel in files.
show_command() {
  local word out=""
  for word in "$@"; do
    if [[ "$word" =~ ^[A-Za-z0-9_@%+=:,./{}-]+$ ]]; then
      out+=" $word"
    elif [[ "$word" =~ [\"\$\`\\!] ]]; then
      out+=" '${word//\'/\'\\\'\'}'"
    else
      out+=" \"$word\""
    fi
  done
  printf '%s\n' "${out# }"
}

# Runs a command that changes something. In dry-run it only prints the command.
# Standard output is thrown away (some az commands print every app setting, secrets included).
run() {
  if [ "$DRY_RUN" = 1 ]; then
    printf 'DRY-RUN  %s\n' "$(show_command "$@" | hide_ids)"
    return 0
  fi
  "$@" >/dev/null 2> >(hide_ids >&2)
}

# Runs a command and keeps what it prints in a variable (never echoed).
# In dry-run it prints the command and stores the placeholder instead.
#   capture VARIABLE PLACEHOLDER command...
capture() {
  local variable="$1" placeholder="$2"
  shift 2
  if [ "$DRY_RUN" = 1 ]; then
    printf 'DRY-RUN  %s\n' "$(show_command "$@" | hide_ids)"
    printf -v "$variable" '%s' "$placeholder"
    return 0
  fi
  local output
  output="$("$@" 2> >(hide_ids >&2))" || fail "A lookup failed (${1:-} ${2:-})."
  printf -v "$variable" '%s' "$output"
}

need_tool() {
  command -v "$1" >/dev/null 2>&1 || fail "$1 is required but not installed."
}

# Real runs need a signed-in az. The check prints nothing.
need_az_login() {
  if [ "$DRY_RUN" = 1 ]; then
    return 0
  fi
  az account show --output none 2>/dev/null || fail "az is not signed in. Sign in first (az login)."
}

check_prefix() {
  [[ "$1" =~ ^[a-z][a-z0-9-]{2,14}$ ]] || fail "The prefix must be 3 to 15 characters: lower-case letters, digits, hyphens, starting with a letter."
}

# Resource names, all built from the short prefix. The scripts that source this file use them.
# shellcheck disable=SC2034
set_names_from_prefix() {
  RG="$1-exp-rg"
  PLAN="$1-exp-plan"
  APP="$1-exp"
  REG_NAME="$1-exp-signin"
}

dry_run_footer() {
  if [ "$DRY_RUN" = 1 ] && [ "${INFRA_NESTED:-0}" != 1 ]; then
    note ""
    note "Dry run: nothing was run, nothing was changed."
  fi
}

# ---------------------------------------------------------------------------
# Added for the two real environments (test and prod). The experiment scripts ignore everything below.
# ---------------------------------------------------------------------------

# UK West: on 25 November 2026 this subscription was refused any App Service plan in UK South (quota 0); UK West allowed B1.
LOCATION="${PORTAL_LOCATION:-ukwest}"
DATABASE_NAME="portal"
ADMIN_LOGIN="portaladmin"
# The packages are built on the runner and shipped in the zip (infra/build-zip.sh), so the web app never builds anything.
# PYTHONPATH puts that folder ahead of the image's own packages, so the shipped gunicorn and uvicorn-worker are the ones used.
PYTHONPATH_FOR_APP="/home/site/wwwroot/.python_packages/lib/site-packages"
# These three settings together switch the server-side build off and point Python at the shipped packages.
APP_SETTINGS_FOR_BUILD_ON_RUNNER="SCM_DO_BUILD_DURING_DEPLOYMENT=false ENABLE_ORYX_BUILD=false PYTHONPATH=$PYTHONPATH_FOR_APP WEBSITES_PORT=8000"
# One worker; trust forwarded headers so redirects stay https; port 8000 is what App Service expects from Python apps.
# "python -m gunicorn" runs the copy found through PYTHONPATH, not the gunicorn program the image puts on its own path.
STARTUP_COMMAND="python -m gunicorn --worker-class uvicorn_worker.UvicornWorker --workers 1 --bind 0.0.0.0:8000 --forwarded-allow-ips='*' --timeout 120 app.main:app"

# Resource names for the real environments, all built from the short prefix.
# shellcheck disable=SC2034
set_environment_names() {
  PREFIX="$1"
  PORTAL_RG="$1-rg"
  PORTAL_PLAN="$1-plan"
  PORTAL_VAULT="$1-kv"
  PORTAL_INSIGHTS="$1-ai"
  PORTAL_WORKSPACE="$1-law"
  PORTAL_ACTION_GROUP="$1-alerts"
  PORTAL_BUDGET="$1-portal-budget"
  PORTAL_FIREWALL_ROLE="$1 portal database firewall"
}

check_environment_name() {
  case "$1" in
    test | prod) ;;
    *) fail "The environment must be 'test' or 'prod'." ;;
  esac
}

app_name_for() { printf '%s-%s' "$PREFIX" "$1"; }
server_name_for() { printf '%s-%s-pg' "$PREFIX" "$1"; }
identity_name_for() { printf '%s-%s-deploy' "$PREFIX" "$1"; }

# A random password with upper case, lower case and digits (Azure's complexity rule) and nothing that needs escaping in a URL.
new_password() {
  python3 -c 'import secrets, string
letters = string.ascii_letters + string.digits
while True:
    password = "".join(secrets.choice(letters) for _ in range(32))
    if any(c.islower() for c in password) and any(c.isupper() for c in password) and any(c.isdigit() for c in password):
        print(password)
        break'
}

# Registers a resource provider only if it is not registered yet.
ensure_provider() {
  local state
  capture state "Registered" az provider show --namespace "$1" --query registrationState --output tsv
  if [ "$state" != "Registered" ]; then
    run az provider register --namespace "$1" --wait
  fi
}

# This machine's public IPv4 address, for temporary firewall rules. Never printed.
# Usage: capture_my_address VARIABLE
capture_my_address() {
  local variable="$1" found
  if [ "$DRY_RUN" = 1 ]; then
    printf 'DRY-RUN  %s\n' "curl -4 -s https://api.ipify.org"
    printf -v "$variable" '%s' "203.0.113.99"
    return 0
  fi
  # Several lookup services, because some networks block one or another.
  local service
  found=""
  for service in https://api.ipify.org https://ifconfig.me/ip https://checkip.amazonaws.com https://icanhazip.com; do
    found="$(curl -4 -s --max-time 10 "$service" | tr -d '[:space:]')" && [ -n "$found" ] && break
    found=""
  done
  [ -n "$found" ] || fail "Could not find this machine's public address."
  [[ "$found" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]] || fail "The address lookup returned something unexpected."
  printf -v "$variable" '%s' "$found"
}

# A short-lived firewall rule for this machine, so a script here can reach one database server. Removed again however the script ends.
# Scripts that use it must set: trap 'remove_temporary_firewall_rule || true; rm -rf "$WORKDIR"' EXIT
# TEMP_RULE_SERVER names the server whose rule must be removed. It is set before the rule is created, so an interrupted
# create is still cleaned up, and never in a dry run, so a dry run cannot delete a real rule on its way out.
TEMP_RULE_NAME="setup-from-this-machine"
TEMP_RULE_SERVER=""
open_database_for_this_machine() {
  local server="$1" my_address
  capture_my_address my_address
  if [ "$DRY_RUN" = 0 ]; then
    TEMP_RULE_SERVER="$server"
  fi
  run az postgres flexible-server firewall-rule create --resource-group "$PORTAL_RG" --server-name "$server" \
    --name "$TEMP_RULE_NAME" --start-ip-address "$my_address" --end-ip-address "$my_address" --output none
}

# Removes this machine's rule if one may exist. A failure is reported with the command to finish it by hand, never hidden.
remove_temporary_firewall_rule() {
  if [ "$DRY_RUN" = 1 ] || [ -z "$TEMP_RULE_SERVER" ]; then
    return 0
  fi
  local server="$TEMP_RULE_SERVER" found
  TEMP_RULE_SERVER=""
  # An interrupted create may never have reached Azure, so look first. If the lookup itself fails, try the delete anyway.
  found="$(az postgres flexible-server firewall-rule list --resource-group "$PORTAL_RG" --server-name "$server" \
    --query "[?name=='${TEMP_RULE_NAME}'].name" --output tsv 2>/dev/null)" || found="unknown"
  if [ -z "$found" ]; then
    return 0
  fi
  if ! az postgres flexible-server firewall-rule delete --resource-group "$PORTAL_RG" --server-name "$server" \
    --name "$TEMP_RULE_NAME" --yes --output none 2> >(hide_ids >&2); then
    printf 'WARNING: could not remove the temporary firewall rule %s on %s. Remove it by hand:\n' "$TEMP_RULE_NAME" "$server" >&2
    printf '  az postgres flexible-server firewall-rule delete --resource-group %s --server-name %s --name %s --yes\n' "$PORTAL_RG" "$server" "$TEMP_RULE_NAME" >&2
    return 1
  fi
}

# The normal way to remove the rule once the work is done. In a dry run it only prints the command.
close_database_for_this_machine() {
  local server="$1"
  if [ "$DRY_RUN" = 1 ]; then
    run az postgres flexible-server firewall-rule delete --resource-group "$PORTAL_RG" --server-name "$server" --name "$TEMP_RULE_NAME" --yes
  else
    remove_temporary_firewall_rule || fail "The temporary firewall rule is still open (see above)."
  fi
}

# A new firewall rule can take up to a minute to start working. Usage: wait_for_database CONNECTION_URL
wait_for_database() {
  if [ "$DRY_RUN" = 1 ]; then
    printf 'DRY-RUN  %s\n' "(wait up to three minutes until the login connects)"
    return 0
  fi
  local attempt
  for attempt in $(seq 1 18); do
    # The connection string goes to Python in the environment, not on its command line, where other programs could read it.
    if PORTAL_PROBE_URL="$1" "${PYTHON:-python3}" -c 'import os, psycopg; psycopg.connect(os.environ["PORTAL_PROBE_URL"], connect_timeout=8).close()' 2>/dev/null; then
      return 0
    fi
    note "   Waiting for the database firewall rule to take effect (attempt $attempt of 18)"
    sleep 10
  done
  fail "The database did not accept a connection from this machine."
}

# Waits until the web app can read a Key Vault reference setting, and stops the script if it never can.
# A role assignment can take minutes to work, and App Service only fetches the secret again when the app's
# settings change, so each retry writes the same reference again. Usage: wait_for_vault_reference APP SETTING REFERENCE
wait_for_vault_reference() {
  local app="$1" setting="$2" reference="$3" status attempt file="$WORKDIR/reference-${1}-${2}.json"
  if [ "$DRY_RUN" = 1 ]; then
    printf 'DRY-RUN  %s\n' "(wait up to three minutes until ${app}'s ${setting} reads Resolved; stop if it never does)"
    return 0
  fi
  jq -n --arg name "$setting" --arg value "$reference" '[{name: $name, value: $value, slotSetting: false}]' >"$file"
  for attempt in 1 2 3 4 5 6; do
    capture status "" az rest --method get --output tsv \
      --url "https://management.azure.com/subscriptions/{subscriptionId}/resourceGroups/${PORTAL_RG}/providers/Microsoft.Web/sites/${app}/config/configreferences/appsettings/${setting}?api-version=2022-03-01" \
      --query properties.status
    if [ "$status" = "Resolved" ]; then
      note "   ${app}: the Key Vault reference ${setting} reads Resolved."
      return 0
    fi
    note "   ${app}: ${setting} reads '${status:-unknown}', not Resolved (attempt ${attempt} of 6)"
    if [ "$attempt" -lt 6 ]; then
      sleep 30
      run az webapp config appsettings set --resource-group "$PORTAL_RG" --name "$app" --settings "@$file" --output none
    fi
  done
  fail "${app} still cannot read ${setting} from the Key Vault. Check the app's role on that secret, then run this script again."
}
