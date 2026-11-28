#!/usr/bin/env bash
# Deletes the production environment: the whole resource group (web app, plan, PostgreSQL server and its data, Key Vault and its secrets, uploaded certificate), the vault name, a leftover custom role and the budget.
# Run by hand when the system is to be removed; it only prints what it would do unless you pass --yes.
# Without it the plan, web app and database server keep costing money, and the budget, vault name and role would be left behind.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source-path=SCRIPTDIR source=lib.sh
source "$HERE/lib.sh"

usage() {
  cat <<'USAGE'
Usage: teardown.sh [--yes] --delete-production <prefix>

THIS DELETES THE PRODUCTION ENVIRONMENT, including the database and everything in it. It cannot be undone.

  <prefix>                    the same prefix environments.sh was run with
  --delete-production         required: delete the resource group (the web app, the plan, the PostgreSQL server and its data,
                              the Key Vault and its secrets, the uploaded certificate), then purge the vault name, remove the
                              custom firewall role if one is left and delete the budget
  --yes                       actually delete. Without it this is a dry run and changes nothing.
  --dry-run                   explicit dry run (the default); wins over --yes

Not touched, delete by hand if wanted: the TrendCraft app registration in Microsoft Entra, and the DNS records for trendcraft.hu.
USAGE
  exit 2
}

DRY_RUN=1
WANT_YES=0 FORCE_DRY=0 DELETE_PRODUCTION=0 PREFIX=""
while [ $# -gt 0 ]; do
  case "$1" in
    --yes) WANT_YES=1 ;;
    --dry-run) FORCE_DRY=1 ;;
    --delete-production) DELETE_PRODUCTION=1 ;;
    -h | --help) usage ;;
    -*) fail "Unknown option $1" ;;
    *) [ -z "$PREFIX" ] || usage; PREFIX="$1" ;;
  esac
  shift
done
if [ -z "$PREFIX" ] || [ "$DELETE_PRODUCTION" != 1 ]; then usage; fi
if [ "$WANT_YES" = 1 ] && [ "$FORCE_DRY" = 0 ]; then DRY_RUN=0; fi
check_prefix "$PREFIX"
set_environment_names "$PREFIX"

need_tool az
need_az_login

# Deletes one resource group, but only if it carries the tag the creating script put on it.
# Usage: delete_the_resource_group GROUP EXPECTED_PURPOSE
delete_the_resource_group() {
  local group="$1" purpose="$2"
  note "Resource group '$group' (everything in it)"
  capture GROUP_EXISTS "true" az group exists --name "$group" --output tsv
  if [ "$GROUP_EXISTS" != "true" ]; then
    note "   It does not exist; nothing to delete."
    return 0
  fi
  capture GROUP_PURPOSE "$purpose" az group show --name "$group" --query "tags.purpose" --output tsv
  [ "$GROUP_PURPOSE" = "$purpose" ] || fail "'$group' is not tagged purpose=$purpose. Refusing to delete it."
  run az group delete --name "$group" --yes --output none
}

# After the group is gone: the Key Vault name stays reserved in soft-delete until purged.
purge_the_key_vault() {
  note "Key Vault name '$PORTAL_VAULT' (soft-deleted with the group; purging frees the name and removes the secrets for good)"
  capture VAULT_DELETED "$PORTAL_VAULT" az keyvault list-deleted --query "[?name=='${PORTAL_VAULT}'].name" --output tsv
  if [ -z "$VAULT_DELETED" ]; then
    note "   Nothing to purge."
    return 0
  fi
  run az keyvault purge --name "$PORTAL_VAULT" --location "$LOCATION"
}

# Role assignments disappear with the group, but a few seconds later; the role definition cannot go until they have.
delete_the_firewall_role() {
  note "Custom role '$PORTAL_FIREWALL_ROLE'"
  capture ROLE_FOUND "$PORTAL_FIREWALL_ROLE" az role definition list --name "$PORTAL_FIREWALL_ROLE" --query "[].roleName" --output tsv
  if [ -z "$ROLE_FOUND" ]; then
    note "   It does not exist; nothing to delete."
    return 0
  fi
  if [ "$DRY_RUN" = 1 ]; then
    run az role definition delete --name "$PORTAL_FIREWALL_ROLE"
    return 0
  fi
  local attempt
  for attempt in 1 2 3 4 5 6; do
    if az role definition delete --name "$PORTAL_FIREWALL_ROLE" 2>/dev/null; then
      return 0
    fi
    note "   The role still has assignments being removed; trying again in 10 seconds (attempt $attempt of 6)"
    sleep 10
  done
  fail "Could not delete the custom role. Run this script again in a few minutes."
}

delete_the_budget() {
  note "Budget '$PORTAL_BUDGET' (belongs to the subscription, not the group)"
  capture BUDGET_FOUND "$PORTAL_BUDGET" az rest --method get --output tsv \
    --url "https://management.azure.com/subscriptions/{subscriptionId}/providers/Microsoft.Consumption/budgets?api-version=2023-05-01" \
    --query "value[?name=='${PORTAL_BUDGET}'].name"
  if [ -z "$BUDGET_FOUND" ]; then
    note "   It does not exist; nothing to delete."
    return 0
  fi
  run az rest --method delete --output none \
    --url "https://management.azure.com/subscriptions/{subscriptionId}/providers/Microsoft.Consumption/budgets/${PORTAL_BUDGET}?api-version=2023-05-01"
}

note "This deletes the production environment."
delete_the_resource_group "$PORTAL_RG" portal
purge_the_key_vault
delete_the_firewall_role
delete_the_budget
note "The TrendCraft app registration in Microsoft Entra and the DNS records for trendcraft.hu are not touched; delete them by hand if you want them gone."

if [ "$DRY_RUN" = 1 ]; then
  note ""
  note "Dry run: nothing was run, nothing was changed. Add --yes to delete for real."
else
  note "Done."
fi
