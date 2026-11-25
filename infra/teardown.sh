#!/usr/bin/env bash
# Deletes the sign-in experiment: the resource group and everything in it, and optionally the app registration.
# Run by hand when the experiment is finished; it only prints what it would do unless you pass --yes.
# Without it the plan and web app keep costing money, and the experiment's app registration stays in the tenant.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
source "$HERE/lib.sh"

usage() {
  cat <<'USAGE'
Usage: teardown.sh [--yes] [--delete-app-registration] <prefix>

  <prefix>                    the same prefix experiment.sh was run with
  --delete-app-registration   also delete the app registration (it lives in the tenant, not in the resource group)
  --yes                       actually delete. Without it this is a dry run and changes nothing.
  --dry-run                   explicit dry run (the default); wins over --yes
USAGE
  exit 2
}

DRY_RUN=1
WANT_YES=0 FORCE_DRY=0 DELETE_REG=0 PREFIX=""
while [ $# -gt 0 ]; do
  case "$1" in
    --yes) WANT_YES=1 ;;
    --dry-run) FORCE_DRY=1 ;;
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

need_tool az
need_az_login

delete_the_resource_group() {
  note "Resource group '$RG' (the plan, the web app and everything else in it)"
  capture GROUP_EXISTS "true" az group exists --name "$RG" --output tsv
  if [ "$GROUP_EXISTS" != "true" ]; then
    note "   It does not exist; nothing to delete."
    return 0
  fi
  # Only delete a group this experiment made: it carries a tag that experiment.sh sets.
  capture GROUP_PURPOSE "signin-experiment" az group show --name "$RG" --query "tags.purpose" --output tsv
  [ "$GROUP_PURPOSE" = "signin-experiment" ] || fail "'$RG' is not tagged as a sign-in experiment group. Refusing to delete it."
  run az group delete --name "$RG" --yes --output none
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

delete_the_resource_group
if [ "$DELETE_REG" = 1 ]; then
  delete_the_app_registration
else
  note "App registration '$REG_NAME' is kept (add --delete-app-registration to remove it)."
fi

if [ "$DRY_RUN" = 1 ]; then
  note ""
  note "Dry run: nothing was run, nothing was changed. Add --yes to delete for real."
else
  note "Done."
fi
