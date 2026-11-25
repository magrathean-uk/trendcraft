#!/usr/bin/env bash
# Deletes what the infra scripts built: the sign-in experiment (default), and with --environments the test and prod group, its Key Vault, its custom role and the budget.
# Run by hand when the work is finished; it only prints what it would do unless you pass --yes.
# Without it the plans, web apps and database servers keep costing money, and the budget, vault name and role would be left behind.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
source "$HERE/lib.sh"

usage() {
  cat <<'USAGE'
Usage: teardown.sh [--yes] [--experiment] [--environments] [--delete-app-registration] <prefix>

  <prefix>                    the same prefix experiment.sh and environments.sh were run with
  --experiment                the sign-in experiment group (the default when neither scope is named)
  --environments              the test and prod group (both web apps, both databases, the Key Vault, monitoring, deploy identities),
                              then the vault name is purged, the custom firewall role removed and the budget deleted
  --delete-app-registration   also delete the experiment's app registration (it lives in the tenant, not in the resource group)
  --yes                       actually delete. Without it this is a dry run and changes nothing.
  --dry-run                   explicit dry run (the default); wins over --yes
USAGE
  exit 2
}

DRY_RUN=1
WANT_YES=0 FORCE_DRY=0 DELETE_REG=0 DO_EXPERIMENT=0 DO_ENVIRONMENTS=0 PREFIX=""
while [ $# -gt 0 ]; do
  case "$1" in
    --yes) WANT_YES=1 ;;
    --dry-run) FORCE_DRY=1 ;;
    --experiment) DO_EXPERIMENT=1 ;;
    --environments) DO_ENVIRONMENTS=1 ;;
    --delete-app-registration) DELETE_REG=1 ;;
    -h | --help) usage ;;
    -*) fail "Unknown option $1" ;;
    *) [ -z "$PREFIX" ] || usage; PREFIX="$1" ;;
  esac
  shift
done
[ -n "$PREFIX" ] || usage
if [ "$WANT_YES" = 1 ] && [ "$FORCE_DRY" = 0 ]; then DRY_RUN=0; fi
check_prefix "$PREFIX"
set_names_from_prefix "$PREFIX"
set_environment_names "$PREFIX"
if [ "$DO_EXPERIMENT" = 0 ] && [ "$DO_ENVIRONMENTS" = 0 ]; then DO_EXPERIMENT=1; fi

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

delete_the_app_registration() {
  note "App registration '$REG_NAME'"
  capture REG_LINES "<client-id>" az ad app list --query "[?displayName=='${REG_NAME}'].appId" --output tsv
  if [ -z "$REG_LINES" ]; then
    note "   It does not exist; nothing to delete."
    return 0
  fi
  if [ "$(printf '%s\n' "$REG_LINES" | grep -c .)" -gt 1 ]; then
    fail "More than one app registration is called '$REG_NAME'. Delete the right one by hand."
  fi
  run az ad app delete --id "$REG_LINES"
}

if [ "$DO_ENVIRONMENTS" = 1 ]; then
  delete_the_resource_group "$PORTAL_RG" portal
  purge_the_key_vault
  delete_the_firewall_role
  delete_the_budget
  note "GitHub is not touched: the 'test' and 'prod' environments and their secrets stay but no longer work. Delete them in the repository settings if you want them gone."
fi
if [ "$DO_EXPERIMENT" = 1 ]; then
  delete_the_resource_group "$RG" signin-experiment
  if [ "$DELETE_REG" = 1 ]; then
    delete_the_app_registration
  else
    note "App registration '$REG_NAME' is kept (add --delete-app-registration to remove it)."
  fi
fi

if [ "$DRY_RUN" = 1 ]; then
  note ""
  note "Dry run: nothing was run, nothing was changed. Add --yes to delete for real."
else
  note "Done."
fi
