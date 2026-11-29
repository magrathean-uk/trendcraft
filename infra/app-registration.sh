#!/usr/bin/env bash
# Creates (or updates) the Entra app registration that sign-in uses, and puts its client secret straight into an app setting.
# Run by sign-in.sh for each app (or by hand); see infra/README.md for the order.
# Without it the web app has nothing to sign people in against, and the permissions would have to be clicked together by hand.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source-path=SCRIPTDIR source=lib.sh
source "$HERE/lib.sh"

GRAPH_APP_ID="00000003-0000-0000-c000-000000000000"
# The four Microsoft Graph delegated permissions we ask for. Checked against Graph itself on every real run.
# User.Read is there only so the server can read the signed-in person's own photo (GET /me/photo in app/profile_photo.py).
OPENID_ID="37f7f235-527c-4136-accd-4a02d197296e"
PROFILE_ID="14dad69e-099b-42c9-810b-d002981feec1"
EMAIL_ID="64a6cdd6-aab1-4aaf-94b8-3cc8405e90d0"
USER_READ_ID="e1fe6dd8-ba31-4d61-89e7-88639da4683d"
SECRET_SETTING="MICROSOFT_PROVIDER_AUTHENTICATION_SECRET"
KEY_VAULT_SECRET_NAME="portal-signin-client-secret"

usage() {
  cat <<'USAGE'
Usage: app-registration.sh [--dry-run] [--rotate-secret] [--registration-key KEY] [--legacy-name NAME] [--extra-host HOST]... [--prune-callbacks] --webapp-rg GROUP --webapp APP [--key-vault VAULT [--secret-name NAME]] <name> <hostname>

  <name>          display name of the app registration
  <hostname>      the web app's host name, for the sign-in redirect address
  --webapp-rg/--webapp   the web app that receives the client secret as an app setting
  --key-vault     store the secret in this Key Vault and point the app setting at it
  --secret-name   the vault secret's name when --key-vault is used (default: portal-signin-client-secret)
  --registration-key stable lower-case key for the registration tag (default: web app name)
  --legacy-name   old display name to adopt once when no tag exists
  --extra-host    a host whose sign-in callback is always kept, bound to the web app or not (the custom domain); may be repeated
  --prune-callbacks  write only the wanted callbacks, removing others already on the registration (default: keep them all)
  --rotate-secret add a new secret even if the app setting already exists
  --dry-run       print the commands without running anything
USAGE
  exit 2
}

WEBAPP_RG="" WEBAPP="" VAULT="" ROTATE=0 REG_KEY="" LEGACY_NAME="" PRUNE=0
EXTRA_HOSTS=()
POSITIONAL=()
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY_RUN=1 ;;
    --rotate-secret) ROTATE=1 ;;
    --prune-callbacks) PRUNE=1 ;;
    --registration-key) REG_KEY="${2:-}"; shift ;;
    --legacy-name) LEGACY_NAME="${2:-}"; shift ;;
    --extra-host) EXTRA_HOSTS+=("${2:-}"); shift ;;
    --webapp-rg) WEBAPP_RG="${2:-}"; shift ;;
    --webapp) WEBAPP="${2:-}"; shift ;;
    --key-vault) VAULT="${2:-}"; shift ;;
    --secret-name) KEY_VAULT_SECRET_NAME="${2:-}"; shift ;;
    -h | --help) usage ;;
    -*) fail "Unknown option $1" ;;
    *) POSITIONAL+=("$1") ;;
  esac
  shift
done
[ "${#POSITIONAL[@]}" -eq 2 ] || usage
if [ -z "$WEBAPP_RG" ] || [ -z "$WEBAPP" ]; then usage; fi
NAME="${POSITIONAL[0]}"
HOSTNAME_ARG="${POSITIONAL[1]}"
[[ "$NAME" =~ ^[A-Za-z0-9][A-Za-z0-9._\ \(\)-]{2,60}$ ]] || fail "The display name contains unsupported characters."
if [ -z "$LEGACY_NAME" ] && [[ "$NAME" =~ ^[a-z0-9-]+$ ]]; then LEGACY_NAME="$NAME"; fi
REG_KEY="${REG_KEY:-$WEBAPP}"
[[ "$REG_KEY" =~ ^[a-z0-9-]+$ ]] || fail "The registration key looks wrong."
[ -z "$LEGACY_NAME" ] || [[ "$LEGACY_NAME" =~ ^[a-z0-9-]+$ ]] || fail "The legacy name looks wrong."
TAG="portal:${REG_KEY}"
[[ "$HOSTNAME_ARG" =~ ^[A-Za-z0-9.-]+$ ]] || fail "The host name looks wrong."
for host in "${EXTRA_HOSTS[@]+"${EXTRA_HOSTS[@]}"}"; do
  [[ "$host" =~ ^[A-Za-z0-9.-]+$ ]] || fail "The extra host name looks wrong."
done
REDIRECT_URI="https://${HOSTNAME_ARG}/.auth/login/aad/callback"

need_tool az
need_az_login

# 1. Make sure the permission IDs are what Microsoft Graph says they are (read-only lookups).
check_graph_permission_id() {
  local scope="$1" expected="$2" found
  capture found "$expected" az ad sp show --id "$GRAPH_APP_ID" --query "oauth2PermissionScopes[?value=='${scope}'].id | [0]" --output tsv
  [ "$found" = "$expected" ] || fail "Graph permission '$scope' has a different ID from the one in this script. Stop and check."
}
note "Checking the Graph permission IDs (openid, profile, email, User.Read)"
check_graph_permission_id openid "$OPENID_ID"
check_graph_permission_id profile "$PROFILE_ID"
check_graph_permission_id email "$EMAIL_ID"
check_graph_permission_id User.Read "$USER_READ_ID"

# 2. The permissions the registration asks for: these four, delegated, and nothing else.
RESOURCES_FILE="$WORKDIR/required-resource-accesses.json"
cat >"$RESOURCES_FILE" <<JSON
[{"resourceAppId":"${GRAPH_APP_ID}","resourceAccess":[
  {"id":"${OPENID_ID}","type":"Scope"},
  {"id":"${PROFILE_ID}","type":"Scope"},
  {"id":"${EMAIL_ID}","type":"Scope"},
  {"id":"${USER_READ_ID}","type":"Scope"}]}]
JSON

# 3. Locate by stable tag, adopting a uniquely named legacy registration once.
note "Creating or updating the app registration '$NAME'"
capture EXISTING "" az ad app list --query "[?contains(tags, '${TAG}')].appId" --output tsv
[ "$(printf '%s' "$EXISTING" | grep -c . || true)" -le 1 ] || fail "Multiple registrations have the same portal tag."
if [ -z "$EXISTING" ] && [ -n "$LEGACY_NAME" ]; then
  capture EXISTING "" az ad app list --query "[?displayName=='${LEGACY_NAME}'].appId" --output tsv
  [ "$(printf '%s' "$EXISTING" | grep -c . || true)" -le 1 ] || fail "Multiple legacy registrations match."
fi
# Keep callbacks for the hostnames currently bound to this web app, and for every --extra-host (the custom domain), so a
# re-run never drops one. The SCM hostname is a deployment endpoint and must never become a sign-in callback.
capture BOUND_HOSTS "[\"$HOSTNAME_ARG\"]" az webapp show --resource-group "$WEBAPP_RG" --name "$WEBAPP" --query hostNames --output json
printf '%s' "$BOUND_HOSTS" | jq -e 'type == "array" and all(.[]; type == "string" and test("^[A-Za-z0-9.-]+$"))' >/dev/null \
  || fail "The web app's bound hostnames could not be verified."
printf '%s' "$BOUND_HOSTS" | jq -e --arg host "$HOSTNAME_ARG" 'index($host) != null' >/dev/null \
  || fail "The requested hostname is not bound to the web app."
CALLBACKS=("$REDIRECT_URI")
while IFS= read -r host; do
  [ -n "$host" ] || continue
  case "$host" in *.scm.azurewebsites.net) continue ;; esac
  case " ${CALLBACKS[*]} " in *" https://${host}/.auth/login/aad/callback "*) continue ;; esac
  CALLBACKS+=("https://${host}/.auth/login/aad/callback")
done < <({ printf '%s\n' "${EXTRA_HOSTS[@]+"${EXTRA_HOSTS[@]}"}"; printf '%s' "$BOUND_HOSTS" | jq -r 'unique[]'; })
# Callbacks already on the registration are kept too (the union is written), unless --prune-callbacks was given.
if [ -n "$EXISTING" ] && [ "$PRUNE" = 0 ]; then
  capture CURRENT_URIS "[]" az ad app show --id "$EXISTING" --query "web.redirectUris || \`[]\`" --output json
  printf '%s' "$CURRENT_URIS" | jq -e 'type == "array" and all(.[]; type == "string")' >/dev/null 2>&1 \
    || fail "The callbacks already on the registration could not be read, so none were changed."
  while IFS= read -r uri; do
    [ -n "$uri" ] || continue
    # Compared element by element: matching inside one joined string loses the last entry's trailing newline.
    present=0
    for wanted in "${CALLBACKS[@]}"; do
      if [ "$wanted" = "$uri" ]; then present=1; break; fi
    done
    [ "$present" = 0 ] || continue
    CALLBACKS+=("$uri")
  done < <(printf '%s' "$CURRENT_URIS" | jq -r '.[]')
fi
CALLBACKS_JSON="$(printf '%s\n' "${CALLBACKS[@]}" | jq -R . | jq -s .)"
SHARED_FLAGS=(--sign-in-audience AzureADMultipleOrgs --web-redirect-uris "${CALLBACKS[@]}" --enable-id-token-issuance true --required-resource-accesses "@$RESOURCES_FILE")
if [ -z "$EXISTING" ]; then
  # One Graph call creates the registration with its tag already on it. If the run stops right after, the next run
  # finds it by the tag instead of making a second one (az ad app create cannot set tags in the same call).
  jq -n --arg name "$NAME" --arg tag "$TAG" --argjson redirects "$CALLBACKS_JSON" --arg privacy "https://${HOSTNAME_ARG}/privacy" \
    --slurpfile resources "$RESOURCES_FILE" '{
      displayName: $name,
      signInAudience: "AzureADMultipleOrgs",
      tags: [$tag],
      web: {redirectUris: $redirects, implicitGrantSettings: {enableIdTokenIssuance: true}},
      requiredResourceAccess: $resources[0],
      info: {privacyStatementUrl: $privacy}}' >"$WORKDIR/new-application.json"
  if [ "$DRY_RUN" = 1 ]; then
    note "   Body of the create call (no secret in it):"
    sed 's/^/   | /' "$WORKDIR/new-application.json" | hide_ids
  fi
  capture CLIENT_ID "<new-client-id>" az rest --method post --resource https://graph.microsoft.com --headers Content-Type=application/json \
    --url "https://graph.microsoft.com/v1.0/applications" --body "@$WORKDIR/new-application.json" --query appId --output tsv
else
  CLIENT_ID="$EXISTING"
  run az ad app update --id "$CLIENT_ID" --display-name "$NAME" "${SHARED_FLAGS[@]}"
fi
# A registration found by its legacy name gets the tag here, without replacing unrelated registration tags.
# A new registration already carries it from the create call.
TAG_PRESENT=true
if [ -n "$EXISTING" ]; then
  capture TAG_PRESENT "" az ad app show --id "$CLIENT_ID" --query "contains(tags, '${TAG}')" --output tsv
fi
if [ "$TAG_PRESENT" != true ]; then
  # az ad app update --add fails while the list is empty, so write the whole list through Graph instead.
  capture APP_OBJECT_ID "<object-id>" az ad app show --id "$CLIENT_ID" --query id --output tsv
  capture CURRENT_TAGS "[]" az ad app show --id "$CLIENT_ID" --query "tags || \`[]\`" --output json
  printf '%s' "$CURRENT_TAGS" | jq -c --arg tag "$TAG" '{tags: ((. // []) + [$tag] | unique)}' >"$WORKDIR/tags.json"
  run az rest --method patch --resource https://graph.microsoft.com --headers Content-Type=application/json \
    --url "https://graph.microsoft.com/v1.0/applications/${APP_OBJECT_ID}" --body "@$WORKDIR/tags.json" --output none
fi
# az ad app update --set fails while "info" is empty, so the privacy address also goes through Graph.
capture APP_OBJECT_ID "<object-id>" az ad app show --id "$CLIENT_ID" --query id --output tsv
jq -n --arg url "https://${HOSTNAME_ARG}/privacy" '{info: {privacyStatementUrl: $url}}' >"$WORKDIR/info.json"
run az rest --method patch --resource https://graph.microsoft.com --headers Content-Type=application/json \
  --url "https://graph.microsoft.com/v1.0/applications/${APP_OBJECT_ID}" --body "@$WORKDIR/info.json" --output none

# The portal's icon as the logo on Microsoft's sign-in screens. az rest alters binary bodies, so curl sends
# the PNG byte for byte; the short-lived Graph token goes to curl through a private file, never the command line.
LOGO_FILE="$HERE/../app/static/apple-touch-icon.png"
if [ "$DRY_RUN" = 1 ]; then
  printf 'DRY-RUN  %s\n' "curl -X PUT https://graph.microsoft.com/v1.0/applications/<object-id>/logo (image/png, apple-touch-icon.png, Graph token from a private file)"
else
  capture APP_OBJECT_ID "" az ad app show --id "$CLIENT_ID" --query id --output tsv
  ( umask 077; printf 'Authorization: Bearer %s\n' "$(az account get-access-token --resource https://graph.microsoft.com --query accessToken --output tsv)" >"$WORKDIR/graph-header" )
  LOGO_STATUS="$(curl -s -o /dev/null -w '%{http_code}' -X PUT -H @"$WORKDIR/graph-header" -H 'Content-Type: image/png' \
    --data-binary "@$LOGO_FILE" "https://graph.microsoft.com/v1.0/applications/${APP_OBJECT_ID}/logo")"
  rm -f "$WORKDIR/graph-header"
  case "$LOGO_STATUS" in
    200 | 204) note "Logo uploaded." ;;
    *) fail "Microsoft Graph refused the logo upload (HTTP $LOGO_STATUS)." ;;
  esac
fi
if [ -n "${PORTAL_PUBLISHER_DOMAIN:-}" ]; then
  capture PUBLISHER_DOMAIN "<publisher-domain>" az ad app show --id "$CLIENT_ID" --query publisherDomain --output tsv
  if [ "$DRY_RUN" = 1 ]; then
    note "Publisher domain would be checked against PORTAL_PUBLISHER_DOMAIN; Microsoft requires changes in Entra admin center."
  elif [ "$PUBLISHER_DOMAIN" != "$PORTAL_PUBLISHER_DOMAIN" ]; then
    fail "Publisher domain differs: select the verified domain in the Entra admin center, then re-run."
  fi
else
  note "PORTAL_PUBLISHER_DOMAIN is absent; publisher domain check skipped."
fi

# 4. The service principal (the tenant's own copy of the app), then admin consent in the home tenant.
note "Making sure the service principal exists and granting admin consent"
capture SP_FOUND "" az ad sp list --filter "appId eq '${CLIENT_ID}'" --query "[].id" --output tsv
if [ -z "$SP_FOUND" ]; then
  run az ad sp create --id "$CLIENT_ID"
fi
# A new service principal can take a little while to become visible, so consent is retried a few times.
consent_granted=0
for attempt in 1 2 3 4 5 6; do
  if run az ad app permission admin-consent --id "$CLIENT_ID"; then
    consent_granted=1
    break
  fi
  note "Consent not accepted yet (attempt $attempt of 6); waiting 10 seconds"
  sleep 10
done
[ "$consent_granted" = 1 ] || fail "Admin consent failed. You need to be Global Administrator in the home tenant."

# 5. The client secret goes straight into the app setting (or Key Vault), never to the screen or to a command line.
capture HAVE_SECRET "" az webapp config appsettings list --resource-group "$WEBAPP_RG" --name "$WEBAPP" --query "[?name=='${SECRET_SETTING}'].name" --output tsv
EXPECTED_REFERENCE="@Microsoft.KeyVault(VaultName=${VAULT};SecretName=${KEY_VAULT_SECRET_NAME})"

# With --key-vault, an existing setting is kept only if it is exactly the reference to our vault secret and that secret
# exists. A plain secret or a reference to anything else stops the script. The value is compared, never shown.
check_existing_secret_setting() {
  local current found
  capture current "$EXPECTED_REFERENCE" az webapp config appsettings list --resource-group "$WEBAPP_RG" --name "$WEBAPP" \
    --query "[?name=='${SECRET_SETTING}'].value | [0]" --output tsv
  if [ "$current" != "$EXPECTED_REFERENCE" ]; then
    unset current
    fail "${SECRET_SETTING} on ${WEBAPP} is not the Key Vault reference to '${KEY_VAULT_SECRET_NAME}' in '${VAULT}'. Run again with --rotate-secret to store a new secret in the vault and point the setting at it."
  fi
  unset current
  capture found "$KEY_VAULT_SECRET_NAME" az keyvault secret list --vault-name "$VAULT" --query "[?name=='${KEY_VAULT_SECRET_NAME}'].name" --output tsv
  [ -n "$found" ] || fail "The vault '${VAULT}' has no secret '${KEY_VAULT_SECRET_NAME}' for the setting to read. Run again with --rotate-secret."
}

if [ -n "$HAVE_SECRET" ] && [ "$ROTATE" = 0 ]; then
  if [ -n "$VAULT" ]; then
    check_existing_secret_setting
    note "The secret setting already points at the vault secret '${KEY_VAULT_SECRET_NAME}'; leaving it alone (use --rotate-secret to replace it)"
  else
    note "The secret setting already exists; leaving it alone (use --rotate-secret to replace it)"
  fi
else
  note "Creating a client secret and storing it"
  capture SECRET "<secret-not-shown>" az ad app credential reset --id "$CLIENT_ID" --append --display-name "portal-signin-$(date -u +%Y%m%d)" --years 1 --query password --output tsv
  SETTING_VALUE="$SECRET"
  if [ -n "$VAULT" ]; then
    SECRET_FILE="$WORKDIR/secret.txt"
    if [ "$DRY_RUN" = 0 ]; then printf '%s' "$SECRET" >"$SECRET_FILE"; fi
    run az keyvault secret set --vault-name "$VAULT" --name "$KEY_VAULT_SECRET_NAME" --file "$SECRET_FILE" --output none
    SETTING_VALUE="$EXPECTED_REFERENCE"
  fi
  SETTING_FILE="$WORKDIR/secret-setting.json"
  escaped="${SETTING_VALUE//\\/\\\\}"
  escaped="${escaped//\"/\\\"}"
  if [ "$DRY_RUN" = 0 ]; then
    printf '[{"name":"%s","value":"%s","slotSetting":false}]' "$SECRET_SETTING" "$escaped" >"$SETTING_FILE"
  fi
  run az webapp config appsettings set --resource-group "$WEBAPP_RG" --name "$WEBAPP" --settings "@$SETTING_FILE" --output none
  unset SECRET SETTING_VALUE escaped
fi

# 6. Check the result: exactly these four permissions, so nothing wider has crept in.
note "Checking the registration holds only openid, profile, email and User.Read"
capture ACTUAL_IDS "$(printf '%s\n%s\n%s\n%s' "$EMAIL_ID" "$OPENID_ID" "$PROFILE_ID" "$USER_READ_ID")" az ad app show --id "$CLIENT_ID" --query "requiredResourceAccess[].resourceAccess[].id" --output tsv
EXPECTED_SORTED="$(printf '%s\n%s\n%s\n%s\n' "$OPENID_ID" "$PROFILE_ID" "$EMAIL_ID" "$USER_READ_ID" | sort)"
ACTUAL_SORTED="$(printf '%s\n' "$ACTUAL_IDS" | sort)"
[ "$ACTUAL_SORTED" = "$EXPECTED_SORTED" ] || fail "The registration holds permissions other than openid, profile, email and User.Read."

note "App registration '$NAME' is ready. Redirect address: $REDIRECT_URI"
dry_run_footer
