# Shared helpers for the infra scripts: dry-run mode, quiet az calls, and hiding of IDs in any error text.
# Sourced by every script in this folder (app-registration, environments, sign-in, monitoring, database-command, deploy, teardown, demo-accounts-cleanup); it is not run on its own.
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

# Replaces anything that looks like an account, tenant or subscription ID. Used on dry-run text, which names only
# the stand-in or chosen resource names.
hide_ids() { sed -E "s/${UUID_REGEX}/<id-hidden>/g"; }

# For anything a real run prints from a tool: IDs, connection strings, Azure host names, IPv4 and IPv6 addresses
# and every resource name built from the prefix (resource group, servers, apps, vault) are replaced.
redact() {
  local names='$^'
  if [ -n "${PREFIX:-}" ]; then names="${PREFIX}-[A-Za-z0-9-]*"; fi
  sed -E \
    -e "s/${UUID_REGEX}/<id-hidden>/g" \
    -e 's#postgres(ql)?://[^[:space:]"'"'"']*#<connection-string-hidden>#g' \
    -e 's/(password|user|host|hostaddr|dbname)=[^[:space:]"'"'"']*/\1=<hidden>/g' \
    -e 's/[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*\.(azure\.com|azure\.net|azurewebsites\.net|windows\.net)/<host-hidden>/g' \
    -e "s/${names}/<name-hidden>/g" \
    -e 's/[0-9]{1,3}(\.[0-9]{1,3}){3}/<address-hidden>/g' \
    -e 's/[0-9A-Fa-f]{0,4}(:[0-9A-Fa-f]{0,4}){3,7}/<address-hidden>/g' \
    -e 's/[0-9A-Fa-f]{0,4}::[0-9A-Fa-f:]*/<address-hidden>/g'
}

# Runs a command that handles a secret or an address and prints its output only through redact. On failure it
# stops with a fixed message.   run_redacted "WHAT IT DOES" command...
run_redacted() {
  local what="$1" log="$WORKDIR/redacted-output.log"
  shift
  if "$@" >"$log" 2>&1; then
    redact <"$log"
    rm -f "$log"
    return 0
  fi
  redact <"$log" >&2
  rm -f "$log"
  fail "${what} failed (its output is above, with names, hosts and addresses hidden)."
}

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
  "$@" >/dev/null 2> >(redact >&2)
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
  output="$("$@" 2> >(redact >&2))" || fail "A lookup failed (${1:-} ${2:-})."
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

dry_run_footer() {
  if [ "$DRY_RUN" = 1 ] && [ "${INFRA_NESTED:-0}" != 1 ]; then
    note ""
    note "Dry run: nothing was run, nothing was changed."
  fi
}

# ---------------------------------------------------------------------------
# The two real environments (test and prod).
# ---------------------------------------------------------------------------

# UK West: on 25 November 2026 this subscription was refused any App Service plan in UK South (quota 0); UK West allowed B1.
LOCATION="${PORTAL_LOCATION:-ukwest}"
DATABASE_NAME="portal"
ADMIN_LOGIN="portaladmin"
# The packages are built on the Mac and shipped in the zip (infra/build-zip.sh, run by infra/deploy.sh), so the web app never builds anything.
# PYTHONPATH puts that folder ahead of the image's own packages, so the shipped gunicorn and uvicorn-worker are the ones used.
PYTHONPATH_FOR_APP="/home/site/wwwroot/.python_packages/lib/site-packages"
# These three settings together switch the server-side build off and point Python at the shipped packages.
APP_SETTINGS_FOR_SHIPPED_PACKAGES="SCM_DO_BUILD_DURING_DEPLOYMENT=false ENABLE_ORYX_BUILD=false PYTHONPATH=$PYTHONPATH_FOR_APP WEBSITES_PORT=8000"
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
# Scripts that use it must set: trap 'rm -rf "$WORKDIR"; firewall_rule_cleanup_on_exit' EXIT (the cleanup last, so its
# warning is the last line printed), and trap 'exit 130' INT, 'exit 143' TERM HUP so Ctrl-C runs it too.
# TEMP_RULE_SERVER names the server whose rule must be removed. It is set before the rule is created, so an interrupted
# create is still cleaned up, never in a dry run, so a dry run cannot delete a real rule on its way out, and cleared
# only once the rule is confirmed gone.
TEMP_RULE_NAME="setup-from-this-machine"
# deploy.sh uses its own name, so a database-command.sh run at the same time keeps its rule.
DEPLOY_RULE_NAME="deploy-from-this-machine"
TEMP_RULE_SERVER=""
# 1 once the create command has returned success. Until then an empty listing may only mean Azure is still applying it.
TEMP_RULE_CREATED=0
# 1 once a removal has run its whole window without confirming the rule gone; the exit cleanup then only reports it.
TEMP_RULE_GAVE_UP=0
# How removal retries: listings and deletes, a pause between, about two and a half minutes in all.
TEMP_RULE_ATTEMPTS=10
TEMP_RULE_PAUSE=15
# After an interrupted create, the rule must be absent from this many listings in a row, one pause apart.
TEMP_RULE_EMPTY_LISTINGS=3

# test or prod, from a server name made by server_name_for. Used in messages instead of the server's name.
environment_of_server() {
  local env="${1#"${PREFIX:-}"-}"
  printf '%s' "${env%-pg}"
}

open_database_for_this_machine() {
  local server="$1" my_address env
  env="$(environment_of_server "$server")"
  capture_my_address my_address
  if [ "$DRY_RUN" = 1 ]; then
    run az postgres flexible-server firewall-rule create --resource-group "$PORTAL_RG" --server-name "$server" \
      --name "$TEMP_RULE_NAME" --start-ip-address "$my_address" --end-ip-address "$my_address" --output none
    return 0
  fi
  TEMP_RULE_SERVER="$server"
  TEMP_RULE_CREATED=0
  TEMP_RULE_GAVE_UP=0
  # Its error text would name the server and this machine's address, so only a fixed message is shown.
  az postgres flexible-server firewall-rule create --resource-group "$PORTAL_RG" --server-name "$server" \
    --name "$TEMP_RULE_NAME" --start-ip-address "$my_address" --end-ip-address "$my_address" --output none >/dev/null 2>&1 \
    || fail "Could not open the temporary firewall rule on the ${env} database."
  TEMP_RULE_CREATED=1
}

# Removes this machine's rule if one may exist, and returns 0 only once a listing shows it gone. Retries for a bounded
# window; the state stays set until then, so the exit cleanup can still see it. Prints only fixed messages.
remove_temporary_firewall_rule() {
  if [ "$DRY_RUN" = 1 ] || [ -z "$TEMP_RULE_SERVER" ]; then
    return 0
  fi
  local server="$TEMP_RULE_SERVER" env found attempt empty=0 needed=1
  env="$(environment_of_server "$server")"
  # A create that never returned may still be on its way into Azure: wait for several empty listings, not one.
  [ "$TEMP_RULE_CREATED" = 1 ] || needed="$TEMP_RULE_EMPTY_LISTINGS"
  for attempt in $(seq 1 "$TEMP_RULE_ATTEMPTS"); do
    if found="$(az postgres flexible-server firewall-rule list --resource-group "$PORTAL_RG" --server-name "$server" \
      --query "[?name=='${TEMP_RULE_NAME}'].name" --output tsv 2>/dev/null)"; then
      if [ -z "$found" ]; then
        empty=$((empty + 1))
        if [ "$empty" -ge "$needed" ]; then
          TEMP_RULE_SERVER=""
          TEMP_RULE_CREATED=0
          return 0
        fi
        note "   Checking the ${env} database firewall rule stays gone (${empty} of ${needed})"
        sleep "$TEMP_RULE_PAUSE"
        continue
      fi
    fi
    # Present, or the listing failed: delete (again). A rule still being created makes the next listing show it.
    empty=0
    if az postgres flexible-server firewall-rule delete --resource-group "$PORTAL_RG" --server-name "$server" \
      --name "$TEMP_RULE_NAME" --yes --output none >/dev/null 2>&1; then
      continue
    fi
    printf 'WARNING: removing the temporary firewall rule on the %s database failed (attempt %s of %s).\n' \
      "$env" "$attempt" "$TEMP_RULE_ATTEMPTS" >&2
    [ "$attempt" -lt "$TEMP_RULE_ATTEMPTS" ] && sleep "$TEMP_RULE_PAUSE"
  done
  TEMP_RULE_GAVE_UP=1
  return 1
}

# The normal way to remove the rule once the work is done. In a dry run it only prints the command.
close_database_for_this_machine() {
  local server="$1"
  if [ "$DRY_RUN" = 1 ]; then
    run az postgres flexible-server firewall-rule delete --resource-group "$PORTAL_RG" --server-name "$server" --name "$TEMP_RULE_NAME" --yes
  else
    remove_temporary_firewall_rule \
      || fail "The temporary firewall rule on the $(environment_of_server "$server") database could not be confirmed removed."
  fi
}

# Last thing a script using the rule runs on exit, however it ends. Retries the removal if no removal has used its
# window yet; if the rule still cannot be confirmed gone, the last line printed says so loudly and how to close it.
firewall_rule_cleanup_on_exit() {
  if [ "$DRY_RUN" = 1 ] || [ -z "$TEMP_RULE_SERVER" ]; then
    return 0
  fi
  if [ "$TEMP_RULE_GAVE_UP" = 0 ] && remove_temporary_firewall_rule; then
    return 0
  fi
  local env
  env="$(environment_of_server "$TEMP_RULE_SERVER")"
  printf '!!! A FIREWALL RULE MAY STILL BE OPEN on the %s database: rule %s could not be confirmed removed. Close it now: az postgres flexible-server firewall-rule delete --resource-group <prefix>-rg --server-name <prefix>-%s-pg --name %s --yes (then the same with "list" to confirm it is gone) !!!\n' \
    "$env" "$TEMP_RULE_NAME" "$env" "$TEMP_RULE_NAME" >&2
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
