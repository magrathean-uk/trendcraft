#!/usr/bin/env bash
# Turns on Microsoft sign-in for the web app: one Entra app registration named TrendCraft, its client secret in the Key Vault, and the authsettingsV2 body from authsettings.json.
# Run by hand after environments.sh (infra/README.md gives the order). Safe to run twice; a re-run keeps the secret and the https://trendcraft.hu callback.
# Without it the app would answer everyone without asking who they are, because App Service authentication would be off.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source-path=SCRIPTDIR source=lib.sh
source "$HERE/lib.sh"

SECRET_SETTING="MICROSOFT_PROVIDER_AUTHENTICATION_SECRET"

usage() {
  cat <<'USAGE'
Usage: sign-in.sh [--dry-run] [--issuer organizations|common] [--owner-access] [--prune-callbacks] <prefix>

  <prefix>     the same prefix environments.sh was run with
  --issuer     the sign-in issuer to write into the settings (default: organizations)
  --owner-access  allow requests through to the app after checking its owner access Key Vault reference
  --prune-callbacks  remove sign-in callbacks that are not bound to the web app and are not the custom domain's
                  (without it every callback already on the registration is kept)
  --dry-run    print the commands without running anything

Optional, read from your environment:
  PORTAL_CUSTOM_DOMAIN     another custom domain whose sign-in callback the registration also keeps; https://trendcraft.hu's is always kept

Needs az signed in as a Global Administrator of the home tenant (it grants admin consent for openid, profile, email and User.Read only).
The client secret is stored in the Key Vault as 'prod-signin-client-secret'; the app may read that one secret and nothing else added here.
Safe to run twice: the client secret is made once and kept.
USAGE
  exit 2
}

PREFIX="" ISSUER_CHOICE="organizations" OWNER_ACCESS=0 PRUNE_CALLBACKS=0
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY_RUN=1 ;;
    --owner-access) OWNER_ACCESS=1 ;;
    --prune-callbacks) PRUNE_CALLBACKS=1 ;;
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
set_environment_names "$PREFIX"
DEFAULT_CUSTOM_DOMAIN="trendcraft.hu"
CUSTOM_DOMAIN="${PORTAL_CUSTOM_DOMAIN:-$DEFAULT_CUSTOM_DOMAIN}"

need_tool az
need_tool jq
need_az_login

# Owner access may only be switched on after the existing app resolves its own exact Key Vault reference.
# It is checked before any registration or authentication configuration is changed.
check_owner_reference() {
  local app expected actual status
  app="$(app_name_for "$ENVIRONMENT")"
  expected="@Microsoft.KeyVault(VaultName=${PORTAL_VAULT};SecretName=${ENVIRONMENT}-owner-auth)"
  capture actual "$expected" az webapp config appsettings list --resource-group "$PORTAL_RG" --name "$app" \
    --query "[?name=='PORTAL_OWNER_AUTH'].value | [0]" --output tsv
  [ "$actual" = "$expected" ] || fail "The app does not have the expected PORTAL_OWNER_AUTH Key Vault reference."
  capture status "Resolved" az rest --method get --output tsv \
    --url "https://management.azure.com/subscriptions/{subscriptionId}/resourceGroups/${PORTAL_RG}/providers/Microsoft.Web/sites/${app}/config/configreferences/appsettings/PORTAL_OWNER_AUTH?api-version=2022-03-01" \
    --query properties.status
  [ "$status" = Resolved ] || fail "The app cannot resolve its PORTAL_OWNER_AUTH Key Vault reference."
}

if [ "$OWNER_ACCESS" = 1 ]; then
  check_owner_reference
fi

# The name Microsoft shows on its sign-in and consent screens.
DISPLAY_NAME="TrendCraft"

sign_in() {
  local app registration host secret_name vault_id principal client_id auth_file dry_flag=()
  app="$(app_name_for "$ENVIRONMENT")"
  registration="${PREFIX}-${ENVIRONMENT}-signin"
  secret_name="${ENVIRONMENT}-signin-client-secret"
  if [ "$DRY_RUN" = 1 ]; then dry_flag=(--dry-run); fi
  # The public domain's callback is always asked for, even when PORTAL_CUSTOM_DOMAIN names another domain.
  local registration_flags=(--extra-host "$DEFAULT_CUSTOM_DOMAIN")
  if [ "$CUSTOM_DOMAIN" != "$DEFAULT_CUSTOM_DOMAIN" ]; then registration_flags+=(--extra-host "$CUSTOM_DOMAIN"); fi
  if [ "$PRUNE_CALLBACKS" = 1 ]; then registration_flags+=(--prune-callbacks); fi

  note "1. App registration '${DISPLAY_NAME}' (work accounts from any organisation, openid profile email User.Read only, admin consent)"
  capture host "${app}.azurewebsites.net" az webapp show --resource-group "$PORTAL_RG" --name "$app" --query defaultHostName --output tsv
  INFRA_NESTED=1 "$HERE/app-registration.sh" "${dry_flag[@]}" --webapp-rg "$PORTAL_RG" --webapp "$app" \
    --key-vault "$PORTAL_VAULT" --secret-name "$secret_name" --registration-key "${PREFIX}-${ENVIRONMENT}" --legacy-name "$registration" \
    "${registration_flags[@]}" "$DISPLAY_NAME" "$host"

  note "2. ${app} may read its own sign-in secret '${secret_name}' from the vault"
  capture vault_id "/subscriptions/<subscription-id>/resourceGroups/${PORTAL_RG}/providers/Microsoft.KeyVault/vaults/${PORTAL_VAULT}" \
    az keyvault show --resource-group "$PORTAL_RG" --name "$PORTAL_VAULT" --query id --output tsv
  capture principal "<app-identity-id>" az webapp identity show --resource-group "$PORTAL_RG" --name "$app" --query principalId --output tsv
  run az role assignment create --assignee-object-id "$principal" --assignee-principal-type ServicePrincipal \
    --role "Key Vault Secrets User" --scope "${vault_id}/secrets/${secret_name}" --output none

  note "3. Sign-in settings for ${app} (authsettingsV2), issuer: ${ISSUER_URL}"
  capture client_id "<client-id>" az ad app list --query "[?contains(tags, 'portal:${PREFIX}-${ENVIRONMENT}')].appId" --output tsv
  [ "$(printf '%s' "$client_id" | grep -c . || true)" -eq 1 ] || fail "Expected exactly one tagged registration."
  auth_file="$WORKDIR/authsettings.json"
  jq --arg issuer "$ISSUER_URL" --arg client "$client_id" --arg secret "$SECRET_SETTING" --argjson owner "$OWNER_ACCESS" \
    'walk(if type == "string" then gsub("__ISSUER__"; $issuer) | gsub("__CLIENT_ID__"; $client) | gsub("__SECRET_SETTING_NAME__"; $secret) else . end)
     | if $owner == 1 then .properties.globalValidation.requireAuthentication = false
         | .properties.globalValidation.unauthenticatedClientAction = "AllowAnonymous"
         | .properties.globalValidation.excludedPaths |= map(select(. != "/")) else . end' \
    "$HERE/authsettings.json" >"$auth_file"
  run az rest --method put --output none \
    --url "https://management.azure.com/subscriptions/{subscriptionId}/resourceGroups/${PORTAL_RG}/providers/Microsoft.Web/sites/${app}/config/authsettingsv2?api-version=2022-03-01" \
    --body "@$auth_file"
  note "   Restarting ${app}: the platform applies new sign-in settings only after a restart."
  run az webapp restart --resource-group "$PORTAL_RG" --name "$app" --output none
  note "4. ${app} must be able to read its sign-in secret from the vault (the role above can take minutes to work)"
  wait_for_vault_reference "$app" "$SECRET_SETTING" "@Microsoft.KeyVault(VaultName=${PORTAL_VAULT};SecretName=${secret_name})"
  if [ "$OWNER_ACCESS" = 1 ]; then
    note "   Owner access is enabled; the app enforces sign-in on its protected routes."
  else
    note "   Everything except the public paths in authsettings.json now redirects to Microsoft sign-in."
  fi
  note "   PORTAL_ALLOWED_TENANTS is separate and is not touched here."
}

note ""
note "=== Sign-in: ${ENVIRONMENT} ==="
sign_in

note ""
note "Next: check the sign-in scope, /healthz and the redirect (infra/README.md, First build, step 7)."
dry_run_footer
