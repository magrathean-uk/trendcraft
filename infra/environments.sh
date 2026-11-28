#!/usr/bin/env bash
# Builds the production environment on Azure from nothing: one resource group holding the app plan, the web app, the PostgreSQL server and the Key Vault.
# Run by hand (dry run first); infra/README.md gives the order. Safe to run twice. teardown.sh --delete-production removes everything it makes.
# Without it there is nowhere to deploy the portal, and the database passwords would have to be made and pasted by hand.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source-path=SCRIPTDIR source=lib.sh
source "$HERE/lib.sh"

PYTHON="${PYTHON:-python3}"

usage() {
  cat <<'USAGE'
Usage: environments.sh [--dry-run] <prefix>

  <prefix>       short name (3 to 15 characters) used to name every resource
  --dry-run      print the commands without running anything

Optional, read from your environment and never printed or written to a file in the repository:
  PORTAL_ALLOWED_TENANTS   comma-separated tenant IDs; set on the web app when present
  PYTHON                   a Python with psycopg installed, used for the database bootstrap (default: python3)

Safe to run twice: every step checks first. Passwords are made once, kept in the Key Vault, and reused.
USAGE
  exit 2
}

PREFIX=""
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY_RUN=1 ;;
    -h | --help) usage ;;
    -*) fail "Unknown option $1" ;;
    *) [ -z "$PREFIX" ] || usage; PREFIX="$1" ;;
  esac
  shift
done
[ -n "$PREFIX" ] || usage
check_prefix "$PREFIX"
set_environment_names "$PREFIX"

need_tool az
need_tool jq
need_tool curl
need_tool python3
need_az_login
if [ "$DRY_RUN" = 0 ]; then
  "$PYTHON" -c 'import psycopg' 2>/dev/null || fail "PYTHON must be a Python with psycopg installed (the project's venv)."
fi

# The temporary firewall rule for this machine is closed however the script ends (helpers are in lib.sh); its cleanup
# runs last, so a warning that it may still be open is the last line printed.
trap 'rm -rf "$WORKDIR"; firewall_rule_cleanup_on_exit' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM HUP

register_providers() {
  note "1. Resource providers (registered only if they are not already)"
  local provider
  for provider in Microsoft.Web Microsoft.DBforPostgreSQL Microsoft.KeyVault; do
    ensure_provider "$provider"
  done
}

create_group_plan_and_vault() {
  note "2. Resource group (UK West, tagged purpose=portal)"
  run az group create --name "$PORTAL_RG" --location "$LOCATION" --tags purpose=portal --output none

  note "3. App Service plan (Linux, B1)"
  capture FOUND "" az appservice plan list --resource-group "$PORTAL_RG" --query "[?name=='${PORTAL_PLAN}'].name" --output tsv
  if [ -z "$FOUND" ]; then
    run az appservice plan create --resource-group "$PORTAL_RG" --name "$PORTAL_PLAN" --location "$LOCATION" --is-linux --sku B1 --output none
  fi

  note "4. Key Vault (role-based access; it holds the database connection strings and the sign-in secret)"
  capture FOUND "" az keyvault list --resource-group "$PORTAL_RG" --query "[?name=='${PORTAL_VAULT}'].name" --output tsv
  if [ -z "$FOUND" ]; then
    run az keyvault create --resource-group "$PORTAL_RG" --name "$PORTAL_VAULT" --location "$LOCATION" \
      --enable-rbac-authorization true --retention-days 7 --tags purpose=portal --output none
  fi
  capture VAULT_ID "/subscriptions/<subscription-id>/resourceGroups/${PORTAL_RG}/providers/Microsoft.KeyVault/vaults/${PORTAL_VAULT}" \
    az keyvault show --resource-group "$PORTAL_RG" --name "$PORTAL_VAULT" --query id --output tsv

  note "   You (the person running this) may manage secrets in the vault; the web app gets far less, below."
  capture MY_OBJECT_ID "<your-object-id>" az ad signed-in-user show --query id --output tsv
  run az role assignment create --assignee-object-id "$MY_OBJECT_ID" --assignee-principal-type User \
    --role "Key Vault Secrets Officer" --scope "$VAULT_ID" --output none
  wait_for_vault_access
}

# A new role assignment can take a minute or two to work; try the vault until it answers.
wait_for_vault_access() {
  if [ "$DRY_RUN" = 1 ]; then
    printf 'DRY-RUN  %s\n' "(wait up to two minutes until: az keyvault secret list --vault-name $PORTAL_VAULT)"
    return 0
  fi
  local attempt
  for attempt in 1 2 3 4 5 6 7 8 9 10 11 12; do
    if az keyvault secret list --vault-name "$PORTAL_VAULT" --maxresults 1 --output none 2>/dev/null; then
      return 0
    fi
    note "   Waiting for the vault permission to take effect (attempt $attempt of 12)"
    sleep 10
  done
  fail "The vault still refuses access. Check the role assignment and run this script again."
}

# Makes the three connection strings once and keeps them in the vault. Nothing is printed.
store_database_urls_once() {
  local host="$1" login secret_name user database password url
  for login in admin owner app; do
    secret_name="${ENVIRONMENT}-${login}-url"
    case "$login" in
      admin) user="$ADMIN_LOGIN" database="postgres" ;;
      owner) user="portal_owner" database="$DATABASE_NAME" ;;
      app) user="portal_app" database="$DATABASE_NAME" ;;
    esac
    capture FOUND "" az keyvault secret list --vault-name "$PORTAL_VAULT" --query "[?name=='${secret_name}'].name" --output tsv
    if [ -n "$FOUND" ]; then
      continue
    fi
    if [ "$DRY_RUN" = 0 ]; then
      password="$(new_password)"
      url="postgresql://${user}:${password}@${host}:5432/${database}?sslmode=require"
      printf '%s' "$url" >"$WORKDIR/secret.txt"
    fi
    run az keyvault secret set --vault-name "$PORTAL_VAULT" --name "$secret_name" --file "$WORKDIR/secret.txt" --output none
    note "   Made the ${login} connection string: random password, stored in the vault as '${secret_name}', not shown."
  done
}

# Reads one stored connection string into a variable. Usage: read_secret VARIABLE secret-name
read_secret() {
  capture "$1" "postgresql://user:password@host:5432/db" az keyvault secret show --vault-name "$PORTAL_VAULT" --name "$2" --query value --output tsv
}

create_web_app() {
  local app
  app="$(app_name_for "$ENVIRONMENT")"
  note "   Web app ${app} (Python 3.13)"
  capture FOUND "" az webapp list --resource-group "$PORTAL_RG" --query "[?name=='${app}'].name" --output tsv
  if [ -z "$FOUND" ]; then
    run az webapp create --resource-group "$PORTAL_RG" --plan "$PORTAL_PLAN" --name "$app" --runtime "PYTHON:3.13" --output none
  fi
  run az webapp config set --resource-group "$PORTAL_RG" --name "$app" --always-on true --startup-file "$STARTUP_COMMAND" \
    --ftps-state Disabled --min-tls-version 1.2 --output none
  run az webapp update --resource-group "$PORTAL_RG" --name "$app" --https-only true --output none
  run az webapp identity assign --resource-group "$PORTAL_RG" --name "$app" --output none
  # shellcheck disable=SC2086
  run az webapp config appsettings set --resource-group "$PORTAL_RG" --name "$app" --output none \
    --settings $APP_SETTINGS_FOR_SHIPPED_PACKAGES ENV="$ENVIRONMENT"
  if [ -n "${PORTAL_ALLOWED_TENANTS:-}" ]; then
    jq -n '[{name: "PORTAL_ALLOWED_TENANTS", value: env.PORTAL_ALLOWED_TENANTS, slotSetting: false}]' >"$WORKDIR/tenants.json"
    run az webapp config appsettings set --resource-group "$PORTAL_RG" --name "$app" --settings "@$WORKDIR/tenants.json" --output none
    note "   (PORTAL_ALLOWED_TENANTS set from your environment; not shown)"
  else
    note "   PORTAL_ALLOWED_TENANTS is not set in your environment, so it was left alone. Set it before anyone signs in (infra/README.md, first build)."
  fi
}

create_database_server() {
  local server admin_password password_file="$WORKDIR/admin-password.txt"
  server="$(server_name_for "$ENVIRONMENT")"
  note "   PostgreSQL server ${server} (Burstable B1ms, version ${PG_VERSION}, 32 GiB, public access)"
  read_secret ADMIN_URL "${ENVIRONMENT}-admin-url"
  # The admin password goes to az in a private file ("@file"), never on the command line, where other programs could read it.
  if [ "$DRY_RUN" = 0 ]; then
    admin_password="${ADMIN_URL#*://"${ADMIN_LOGIN}":}"
    admin_password="${admin_password%%@*}"
    printf '%s' "$admin_password" >"$password_file"
    unset admin_password
  fi
  capture FOUND "" az postgres flexible-server list --resource-group "$PORTAL_RG" --query "[?name=='${server}'].name" --output tsv
  if [ -z "$FOUND" ]; then
    run az postgres flexible-server create --resource-group "$PORTAL_RG" --name "$server" --location "$LOCATION" \
      --tier Burstable --sku-name Standard_B1ms --version "$PG_VERSION" --storage-size 32 \
      --storage-auto-grow Disabled --backup-retention 7 --zonal-resiliency Disabled \
      --admin-user "$ADMIN_LOGIN" --admin-password "@${password_file}" \
      --public-access None --tags purpose=portal --yes --output none
    rm -f "$password_file"
    note "   Removing the empty sample database the service adds (the real one is made by the bootstrap)."
    run az postgres flexible-server db delete --resource-group "$PORTAL_RG" --server-name "$server" --name flexibleserverdb --yes
  fi
  # "--public-access None" is documented as public mode with no rules, but az 2.90 creates the server private.
  # Public mode with no rules lets nobody in until the per-address firewall rules below exist.
  capture ACCESS "Enabled" az postgres flexible-server show --resource-group "$PORTAL_RG" --name "$server" --query network.publicNetworkAccess --output tsv
  if [ "$ACCESS" != "Enabled" ]; then
    note "   Switching on public access (no firewall rules yet, so nothing can connect)."
    run az postgres flexible-server update --resource-group "$PORTAL_RG" --name "$server" --public-access Enabled --yes --output none
  fi
}

# One firewall rule per address the web app may call from. Rules this script made earlier for addresses that are no longer listed are removed.
sync_firewall_rules() {
  local app server addresses ip wanted existing rule
  app="$(app_name_for "$ENVIRONMENT")"
  server="$(server_name_for "$ENVIRONMENT")"
  capture addresses "203.0.113.10,203.0.113.11" az webapp show --resource-group "$PORTAL_RG" --name "$app" --query possibleOutboundIpAddresses --output tsv
  if [ "$DRY_RUN" = 1 ]; then
    note "   (A dry run uses two example addresses; a real run reads the app's own list.)"
  fi
  wanted=""
  for ip in ${addresses//,/ }; do
    rule="webapp-${ip//./-}"
    wanted+=" $rule"
    run az postgres flexible-server firewall-rule create --resource-group "$PORTAL_RG" --server-name "$server" \
      --name "$rule" --start-ip-address "$ip" --end-ip-address "$ip" --output none
  done
  capture existing "" az postgres flexible-server firewall-rule list --resource-group "$PORTAL_RG" --server-name "$server" \
    --query "[?starts_with(name, 'webapp-')].name" --output tsv
  for rule in $existing; do
    case " $wanted " in
      *" $rule "*) ;;
      *) run az postgres flexible-server firewall-rule delete --resource-group "$PORTAL_RG" --server-name "$server" --name "$rule" --yes ;;
    esac
  done
  check_no_other_firewall_rules "$server"
}

# Every rule on the server must be one of the scripts' own. A rule open to every address (start 0.0.0.0, which is also
# what "allow Azure services" makes) stops the script; any other rule it did not make is listed, not deleted.
check_no_other_firewall_rules() {
  local server="$1" all name start unknown=""
  capture all "" az postgres flexible-server firewall-rule list --resource-group "$PORTAL_RG" --server-name "$server" \
    --query "[].[name, startIpAddress]" --output tsv
  if [ "$DRY_RUN" = 1 ]; then
    note "   (A real run then stops on any rule starting at 0.0.0.0 and lists any rule these scripts did not make.)"
    return 0
  fi
  while IFS=$'\t' read -r name start; do
    [ -n "$name" ] || continue
    if [ "$start" = "0.0.0.0" ]; then
      fail "Firewall rule '${name}' on the ${ENVIRONMENT} database starts at 0.0.0.0, so it lets in Azure services or every address. Delete it (az postgres flexible-server firewall-rule delete --resource-group <prefix>-rg --server-name <prefix>-${ENVIRONMENT}-pg --name ${name} --yes) and run this script again."
    fi
    case "$name" in
      webapp-*) ;;
      "$TEMP_RULE_NAME") note "   Note: '${name}' is this machine's temporary rule (left by an interrupted run, or another run is in progress); the database bootstrap below replaces and removes it." ;;
      "$DEPLOY_RULE_NAME") note "   Note: '${name}' belongs to infra/deploy.sh. The deployment removes it; if no deployment is running, it is stale and can be deleted." ;;
      *) unknown+=" ${name}" ;;
    esac
  done <<<"$all"
  if [ -n "$unknown" ]; then
    printf 'WARNING: the %s database has firewall rules these scripts did not make, left in place:%s\n' "$ENVIRONMENT" "$unknown" >&2
    printf '         Check them in the portal or delete each with: az postgres flexible-server firewall-rule delete --resource-group <prefix>-rg --server-name <prefix>-%s-pg --name <rule> --yes\n' "$ENVIRONMENT" >&2
  fi
}

# Roles and the database, created as the server admin from this machine through a short-lived firewall rule.
bootstrap_database() {
  local server
  server="$(server_name_for "$ENVIRONMENT")"
  note "   Database bootstrap: roles portal_owner, portal_app, portal_ops and the database (infra/README.md, Database bootstrap on Azure)"
  open_database_for_this_machine "$server"
  read_secret ADMIN_URL "${ENVIRONMENT}-admin-url"
  read_secret OWNER_URL "${ENVIRONMENT}-owner-url"
  read_secret APP_URL "${ENVIRONMENT}-app-url"
  note "   (The connection strings travel in this script's environment only; they are not printed.)"
  (
    export ADMIN_DATABASE_URL="$ADMIN_URL" OWNER_DATABASE_URL="$OWNER_URL" DATABASE_URL="$APP_URL"
    wait_for_database "$ADMIN_URL"
    run "$PYTHON" "$HERE/azure_bootstrap.py"
  )
  close_database_for_this_machine "$server"
}

# The app may read exactly one secret: its own DATABASE_URL. It gets no role on the vault as a whole.
give_app_its_database_url() {
  local app secret_name principal secret_scope
  app="$(app_name_for "$ENVIRONMENT")"
  secret_name="${ENVIRONMENT}-app-url"
  capture principal "<app-identity-id>" az webapp identity show --resource-group "$PORTAL_RG" --name "$app" --query principalId --output tsv
  secret_scope="${VAULT_ID}/secrets/${secret_name}"
  note "   ${app}'s identity may read the secret '${secret_name}' and nothing else in the vault"
  run az role assignment create --assignee-object-id "$principal" --assignee-principal-type ServicePrincipal \
    --role "Key Vault Secrets User" --scope "$secret_scope" --output none
  run az webapp config appsettings set --resource-group "$PORTAL_RG" --name "$app" --output none \
    --settings "DATABASE_URL=$(database_url_reference)"
}

database_url_reference() { printf '@Microsoft.KeyVault(SecretUri=https://%s.vault.azure.net/secrets/%s-app-url/)' "$PORTAL_VAULT" "$ENVIRONMENT"; }

# The app must actually be able to read its DATABASE_URL from the vault before the script reports success.
check_vault_reference() {
  wait_for_vault_reference "$(app_name_for "$ENVIRONMENT")" DATABASE_URL "$(database_url_reference)"
}

register_providers
create_group_plan_and_vault

note ""
note "Looking up the newest PostgreSQL major version offered in UK West (16 or later)"
capture PG_VERSION "18" az rest --method get --output tsv \
  --url "https://management.azure.com/subscriptions/{subscriptionId}/providers/Microsoft.DBforPostgreSQL/locations/${LOCATION}/capabilities?api-version=2024-08-01" \
  --query "value[0].supportedServerVersions[].name"
if [ "$DRY_RUN" = 0 ]; then
  PG_VERSION="$(printf '%s\n' "$PG_VERSION" | sort -n | tail -n 1)"
  if ! [[ "$PG_VERSION" =~ ^[0-9]+$ ]] || [ "$PG_VERSION" -lt 16 ]; then
    fail "Could not find a PostgreSQL version of 16 or later offered in UK West."
  fi
  note "   Using version ${PG_VERSION}. The PostgreSQL that ./check.sh uses on this Mac should be the same major version."
fi

SERVER="$(server_name_for "$ENVIRONMENT")"
note ""
note "5. Database connection strings (made once, kept in the vault)"
store_database_urls_once "${SERVER}.postgres.database.azure.com"
note "6. Web app"
create_web_app
note "7. Database server"
create_database_server
note "8. Database firewall: one rule per address the web app can call from"
sync_firewall_rules
note "9. Database roles and database"
bootstrap_database
note "10. The web app reads its own DATABASE_URL from the vault"
give_app_its_database_url
check_vault_reference

note ""
note "Web app: https://$(app_name_for "$ENVIRONMENT").azurewebsites.net (nothing is deployed yet)"
note "Next: infra/sign-in.sh, infra/budget.sh, the first seed with infra/database-command.sh, then infra/deploy.sh (infra/README.md, first build)."
dry_run_footer
