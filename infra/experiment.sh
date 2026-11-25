#!/usr/bin/env bash
# Builds the sign-in experiment on Azure: one resource group, one small web app, the app registration and the sign-in settings.
# Run by hand on Thursday morning (dry-run first); teardown.sh removes everything it makes. Order and checks are in infra/README.md.
# Without it the bare identity app has nowhere to run, and the sign-in behaviour (scope, issuer, second tenant) cannot be tested.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
# shellcheck source=lib.sh
source "$HERE/lib.sh"

# LOCATION and STARTUP_COMMAND come from lib.sh, so the experiment and the real apps start the same way.
SECRET_SETTING="MICROSOFT_PROVIDER_AUTHENTICATION_SECRET"

usage() {
  cat <<'USAGE'
Usage: PORTAL_ALLOWED_TENANTS=<id,id,...> experiment.sh [--dry-run] [--issuer organizations|common] [--auth-only] <prefix>

  <prefix>       short name (3 to 15 characters) used to name every resource
  --issuer       which sign-in issuer to write into the settings (default: organizations)
  --auth-only    only re-apply the sign-in settings (use after switching --issuer); no create, no deploy
  --dry-run      print the commands without running anything

PORTAL_ALLOWED_TENANTS is read from the environment, written to the app setting from a private file, and never printed.
Safe to run twice: every step checks first or is idempotent.
USAGE
  exit 2
}

ISSUER_CHOICE="organizations" AUTH_ONLY=0 PREFIX=""
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY_RUN=1 ;;
    --auth-only) AUTH_ONLY=1 ;;
    --issuer) ISSUER_CHOICE="${2:-}"; shift ;;
    -h | --help) usage ;;
    -*) fail "Unknown option $1" ;;
    *) [ -z "$PREFIX" ] || usage; PREFIX="$1" ;;
  esac
  shift
done
[ -n "$PREFIX" ] || usage
case "$ISSUER_CHOICE" in
  organizations | common) ISSUER_URL="https://login.microsoftonline.com/${ISSUER_CHOICE}/v2.0" ;;
  *) fail "--issuer must be 'organizations' or 'common'." ;;
esac
check_prefix "$PREFIX"
set_names_from_prefix "$PREFIX"

need_tool az
need_tool jq
need_tool git
need_az_login

if [ "$AUTH_ONLY" = 0 ] && [ "$DRY_RUN" = 0 ] && [ -z "${PORTAL_ALLOWED_TENANTS:-}" ]; then
  fail "Set PORTAL_ALLOWED_TENANTS (comma-separated tenant IDs) in your environment first."
fi
if [ "$AUTH_ONLY" = 0 ] && [ "$DRY_RUN" = 1 ] && [ -z "${PORTAL_ALLOWED_TENANTS:-}" ]; then
  note "Note: PORTAL_ALLOWED_TENANTS is not set here. A real run would stop until it is."
fi

create_infrastructure() {
  note "1. Resource provider (Microsoft.Web must be registered)"
  capture WEB_STATE "Registered" az provider show --namespace Microsoft.Web --query registrationState --output tsv
  if [ "$WEB_STATE" != "Registered" ]; then
    run az provider register --namespace Microsoft.Web --wait
  fi

  note "2. Resource group (UK West)"
  run az group create --name "$RG" --location "$LOCATION" --tags purpose=signin-experiment --output none

  note "3. App Service plan (Linux, B1)"
  capture PLAN_FOUND "" az appservice plan list --resource-group "$RG" --query "[?name=='${PLAN}'].name" --output tsv
  if [ -z "$PLAN_FOUND" ]; then
    run az appservice plan create --resource-group "$RG" --name "$PLAN" --location "$LOCATION" --is-linux --sku B1 --output none
  fi

  note "4. Web app (Python 3.13)"
  capture APP_FOUND "" az webapp list --resource-group "$RG" --query "[?name=='${APP}'].name" --output tsv
  if [ -z "$APP_FOUND" ]; then
    run az webapp create --resource-group "$RG" --plan "$PLAN" --name "$APP" --runtime "PYTHON:3.13" --output none
  fi

  note "5. Web app configuration (Always On, start command, https only, no FTP)"
  run az webapp config set --resource-group "$RG" --name "$APP" --always-on true --startup-file "$STARTUP_COMMAND" --ftps-state Disabled --min-tls-version 1.2 --output none
  run az webapp update --resource-group "$RG" --name "$APP" --https-only true --output none

  note "6. App settings (the allow-list goes in from a private file and is not shown)"
  # shellcheck disable=SC2086
  run az webapp config appsettings set --resource-group "$RG" --name "$APP" --output none \
    --settings $APP_SETTINGS_FOR_BUILD_ON_RUNNER ENV=test APP_VERSION=experiment PORTAL_EXPERIMENT=1
  TENANTS_FILE="$WORKDIR/allowed-tenants.json"
  if [ "$DRY_RUN" = 0 ]; then
    jq -n '[{name: "PORTAL_ALLOWED_TENANTS", value: env.PORTAL_ALLOWED_TENANTS, slotSetting: false}]' >"$TENANTS_FILE"
  fi
  run az webapp config appsettings set --resource-group "$RG" --name "$APP" --settings "@$TENANTS_FILE" --output none
  note "   (PORTAL_ALLOWED_TENANTS is set from your environment; its value is not printed)"
}

register_the_app() {
  note "7. App registration, client secret and admin consent"
  local dry_flag=()
  if [ "$DRY_RUN" = 1 ]; then dry_flag=(--dry-run); fi
  INFRA_NESTED=1 "$HERE/app-registration.sh" "${dry_flag[@]}" --webapp-rg "$RG" --webapp "$APP" "$REG_NAME" "$HOST"
}

deploy_the_code() {
  note "8. Deploy the repository as a zip (committed files plus the packages built here)"
  if [ -n "$(git -C "$ROOT" status --porcelain)" ]; then
    note "   Warning: there are uncommitted changes; they will not be deployed."
  fi
  ZIP_FILE="$WORKDIR/site.zip"
  # The packages are installed here and shipped in the zip; the web app does not build.
  if [ "$DRY_RUN" = 1 ]; then
    note "DRY-RUN  $HERE/build-zip.sh $ZIP_FILE"
  else
    "$HERE/build-zip.sh" "$ZIP_FILE"
  fi
  run az webapp deploy --resource-group "$RG" --name "$APP" --src-path "$ZIP_FILE" --type zip --restart true --output none
}

apply_sign_in_settings() {
  note "9. Sign-in settings (authsettingsV2), issuer: $ISSUER_URL"
  AUTH_FILE="$WORKDIR/authsettings.json"
  jq --arg issuer "$ISSUER_URL" --arg client "$CLIENT_ID" --arg secret "$SECRET_SETTING" \
    'walk(if type == "string" then gsub("__ISSUER__"; $issuer) | gsub("__CLIENT_ID__"; $client) | gsub("__SECRET_SETTING_NAME__"; $secret) else . end)' \
    "$HERE/authsettings.json" >"$AUTH_FILE"
  if [ "$DRY_RUN" = 1 ]; then
    note "   Body that would be sent (client ID is a placeholder in a dry run):"
    sed 's/^/   | /' "$AUTH_FILE"
  fi
  run az rest --method put --output none \
    --url "https://management.azure.com/subscriptions/{subscriptionId}/resourceGroups/${RG}/providers/Microsoft.Web/sites/${APP}/config/authsettingsv2?api-version=2022-03-01" \
    --body "@$AUTH_FILE"
  note "   Restarting the app: the platform applied new sign-in settings only after a restart (experiment, 25 November 2026)."
  run az webapp restart --resource-group "$RG" --name "$APP" --output none
}

if [ "$AUTH_ONLY" = 0 ]; then
  create_infrastructure
fi

note "Looking up the web app's default host name"
capture HOST "${APP}.azurewebsites.net" az webapp show --resource-group "$RG" --name "$APP" --query defaultHostName --output tsv

if [ "$AUTH_ONLY" = 0 ]; then
  register_the_app
  deploy_the_code
fi

note "Looking up the app registration's client ID (not shown)"
capture CLIENT_LINES "<client-id>" az ad app list --query "[?displayName=='${REG_NAME}'].appId" --output tsv
CLIENT_ID="$(printf '%s\n' "$CLIENT_LINES" | head -n 1)"
[ -n "$CLIENT_ID" ] || fail "No app registration called '$REG_NAME' was found. Run without --auth-only first."
apply_sign_in_settings

note ""
note "Experiment app:   https://${HOST}/"
note "Health check:     https://${HOST}/healthz"
note "Sign-in start:    https://${HOST}/.auth/login/aad"
note "Next: the Thursday checks in infra/README.md. Remove everything afterwards with infra/teardown.sh."
dry_run_footer
