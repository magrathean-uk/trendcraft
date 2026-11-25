#!/usr/bin/env bash
# Connects GitHub to Azure without a stored password: one managed identity per environment trusted by exactly one GitHub environment, plus the two GitHub environments and their secrets.
# Run by hand after environments.sh; infra/README.md gives the order. Safe to run twice. Takes the repository as owner/name and never prints a secret value.
# Without it the pipeline could not log in to Azure, could not open the database firewall for a migration, and prod would not wait for approval.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
source "$HERE/lib.sh"

usage() {
  cat <<'USAGE'
Usage: github-setup.sh [--dry-run] [--only test|prod] <prefix> <owner/repository>

  <prefix>            the same prefix environments.sh was run with
  <owner/repository>  the GitHub repository that holds the workflows, for example example-owner/portal
  --only              set up one environment
  --dry-run           print the commands without running anything

Needs az (signed in as an owner of the subscription) and gh (signed in, allowed to administer the repository).
Secret values are sent to GitHub from memory and are never printed or written to a file.
Safe to run twice.
USAGE
  exit 2
}

ONLY="" PREFIX="" REPO=""
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY_RUN=1 ;;
    --only) ONLY="${2:-}"; shift; check_environment_name "$ONLY" ;;
    -h | --help) usage ;;
    -*) fail "Unknown option $1" ;;
    *)
      if [ -z "$PREFIX" ]; then PREFIX="$1"; elif [ -z "$REPO" ]; then REPO="$1"; else usage; fi
      ;;
  esac
  shift
done
if [ -z "$PREFIX" ] || [ -z "$REPO" ]; then usage; fi
check_prefix "$PREFIX"
[[ "$REPO" =~ ^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$ ]] || fail "The repository must look like owner/name."
set_environment_names "$PREFIX"
REPO_OWNER="${REPO%%/*}"
if [ -n "$ONLY" ]; then ENVIRONMENTS=("$ONLY"); else ENVIRONMENTS=(test prod); fi

need_tool az
need_tool gh
need_tool jq
need_az_login
if [ "$DRY_RUN" = 0 ]; then
  gh auth status >/dev/null 2>&1 || fail "gh is not signed in. Sign in first (gh auth login)."
fi

# Sends one secret to a GitHub environment. The value never appears in a command line or a file.
# Usage: set_github_secret ENVIRONMENT NAME VALUE DESCRIPTION
set_github_secret() {
  local environment="$1" name="$2" value="$3" description="$4"
  if [ "$DRY_RUN" = 1 ]; then
    printf 'DRY-RUN  %s\n' "gh secret set $name --env $environment --repo $REPO   (value: $description; not shown)"
    return 0
  fi
  printf '%s' "$value" | gh secret set "$name" --env "$environment" --repo "$REPO" >/dev/null
}

# ---------------------------------------------------------------------------
# Azure side
# ---------------------------------------------------------------------------

create_database_firewall_role() {
  note "1. Custom role '${PORTAL_FIREWALL_ROLE}': read the database server and add or remove its firewall rules, nothing else"
  capture SUBSCRIPTION_ID "<subscription-id>" az account show --query id --output tsv
  ROLE_FILE="$WORKDIR/firewall-role.json"
  jq -n --arg name "$PORTAL_FIREWALL_ROLE" --arg scope "/subscriptions/${SUBSCRIPTION_ID}/resourceGroups/${PORTAL_RG}" '{
    Name: $name,
    IsCustom: true,
    Description: "Lets the pipeline open and close PostgreSQL firewall rules for the migration job. Cannot read data, change settings or delete servers.",
    Actions: [
      "Microsoft.DBforPostgreSQL/flexibleServers/read",
      "Microsoft.DBforPostgreSQL/flexibleServers/firewallRules/read",
      "Microsoft.DBforPostgreSQL/flexibleServers/firewallRules/write",
      "Microsoft.DBforPostgreSQL/flexibleServers/firewallRules/delete",
      "Microsoft.DBforPostgreSQL/locations/azureAsyncOperation/read",
      "Microsoft.DBforPostgreSQL/locations/operationResults/read"
    ],
    NotActions: [],
    AssignableScopes: [$scope]
  }' >"$ROLE_FILE"
  if [ "$DRY_RUN" = 1 ]; then
    note "   Role definition that would be sent:"
    sed 's/^/   | /' "$ROLE_FILE"
  fi
  capture FOUND "" az role definition list --name "$PORTAL_FIREWALL_ROLE" --query "[].roleName" --output tsv
  if [ -z "$FOUND" ]; then
    run az role definition create --role-definition "@$ROLE_FILE"
  else
    run az role definition update --role-definition "@$ROLE_FILE"
  fi
}

# One managed identity per environment, trusted only by that GitHub environment.
create_identity_for() {
  local env="$1" identity
  identity="$(identity_name_for "$env")"
  note "   Managed identity ${identity}"
  capture CLIENT_ID "<client-id>" az identity create --resource-group "$PORTAL_RG" --name "$identity" --location "$LOCATION" \
    --tags purpose=portal --query clientId --output tsv
  capture PRINCIPAL_ID "<principal-id>" az identity show --resource-group "$PORTAL_RG" --name "$identity" --query principalId --output tsv
  note "   Federated credential: only a workflow job running in the GitHub environment '${env}' of ${REPO} may sign in as it"
  # GitHub now presents the subject with the owner's and repository's numeric IDs (25 November 2026):
  # repo:<owner>@<owner id>/<repository>@<repository id>:environment:<env>. The plain form no longer matches.
  local owner_id repo_id
  capture owner_id "<owner-id>" gh api "repos/${REPO}" --jq .owner.id
  capture repo_id "<repo-id>" gh api "repos/${REPO}" --jq .id
  run az identity federated-credential create --resource-group "$PORTAL_RG" --identity-name "$identity" --name "github-${env}" \
    --issuer "https://token.actions.githubusercontent.com" \
    --subject "repo:${REPO%%/*}@${owner_id}/${REPO#*/}@${repo_id}:environment:${env}" \
    --audiences "api://AzureADTokenExchange" --output none
}

assign_roles_for() {
  local env="$1" app server app_id server_id
  app="$(app_name_for "$env")"
  server="$(server_name_for "$env")"
  capture app_id "/subscriptions/<subscription-id>/resourceGroups/${PORTAL_RG}/providers/Microsoft.Web/sites/${app}" \
    az webapp show --resource-group "$PORTAL_RG" --name "$app" --query id --output tsv
  capture server_id "/subscriptions/<subscription-id>/resourceGroups/${PORTAL_RG}/providers/Microsoft.DBforPostgreSQL/flexibleServers/${server}" \
    az postgres flexible-server show --resource-group "$PORTAL_RG" --name "$server" --query id --output tsv
  note "   Roles: Website Contributor on the ${env} web app only; the firewall role on the ${env} database server only"
  run az role assignment create --assignee-object-id "$PRINCIPAL_ID" --assignee-principal-type ServicePrincipal \
    --role "Website Contributor" --scope "$app_id" --output none
  run az role assignment create --assignee-object-id "$PRINCIPAL_ID" --assignee-principal-type ServicePrincipal \
    --role "$PORTAL_FIREWALL_ROLE" --scope "$server_id" --output none
}

# ---------------------------------------------------------------------------
# GitHub side
# ---------------------------------------------------------------------------

# Creates the environment. Only the main branch may deploy to it; prod also waits for the repository owner to approve.
create_github_environment() {
  local env="$1" body="$WORKDIR/environment-${1}.json" owner_id
  if [ "$env" = "prod" ]; then
    capture OWNER_TYPE "User" gh api "repos/${REPO}" --jq .owner.type
    [ "$OWNER_TYPE" = "User" ] || fail "The repository belongs to an organisation. Add a required reviewer to 'prod' by hand and re-run with --only test (the deploy switch stays off until prod has its identity and secrets)."
    capture owner_id "0" gh api "users/${REPO_OWNER}" --jq .id
    jq -n --argjson id "$owner_id" '{
      deployment_branch_policy: {protected_branches: false, custom_branch_policies: true},
      prevent_self_review: false,
      reviewers: [{type: "User", id: $id}]}' >"$body"
    note "   Environment prod: required reviewer is the repository owner, deployments only from main"
  else
    jq -n '{deployment_branch_policy: {protected_branches: false, custom_branch_policies: true}}' >"$body"
    note "   Environment ${env}: deployments only from main, no approval needed"
  fi
  run gh api --method PUT "repos/${REPO}/environments/${env}" --input "$body"
  capture FOUND "" gh api "repos/${REPO}/environments/${env}/deployment-branch-policies" --jq '.branch_policies[] | select(.name == "main") | .name'
  if [ -z "$FOUND" ]; then
    run gh api --method POST "repos/${REPO}/environments/${env}/deployment-branch-policies" -f name=main -f type=branch
  fi
}

send_github_secrets_for() {
  local env="$1" tenant_id sub_id owner_url
  capture tenant_id "<tenant-id>" az account show --query tenantId --output tsv
  capture sub_id "<subscription-id>" az account show --query id --output tsv
  capture owner_url "postgresql://portal_owner:password@host:5432/portal" az keyvault secret show --vault-name "$PORTAL_VAULT" --name "${env}-owner-url" --query value --output tsv
  set_github_secret "$env" AZURE_CLIENT_ID "$CLIENT_ID" "the ${env} identity's client ID"
  set_github_secret "$env" AZURE_TENANT_ID "$tenant_id" "the tenant ID"
  set_github_secret "$env" AZURE_SUBSCRIPTION_ID "$sub_id" "the subscription ID"
  set_github_secret "$env" PORTAL_PREFIX "$PREFIX" "the resource name prefix; the workflows build every resource name from it"
  set_github_secret "$env" OWNER_DATABASE_URL "$owner_url" "the portal_owner connection string, read from the Key Vault"
}

# ---------------------------------------------------------------------------

create_database_firewall_role

for environment in "${ENVIRONMENTS[@]}"; do
  note ""
  note "=== Environment: ${environment} ==="
  note "2. Azure identity for ${environment}"
  create_identity_for "$environment"
  assign_roles_for "$environment"
  note "3. GitHub environment ${environment}"
  create_github_environment "$environment"
  note "4. GitHub secrets for ${environment} (values are not shown)"
  send_github_secrets_for "$environment"
done

# True when this GitHub environment already has the secrets the pipeline signs in and migrates with (names only; values are never read).
environment_has_its_secrets() {
  local env="$1" names
  names="$(gh api "repos/${REPO}/environments/${env}/secrets" --jq '.secrets[].name' 2>/dev/null)" || return 1
  grep -qx AZURE_CLIENT_ID <<<"$names" && grep -qx OWNER_DATABASE_URL <<<"$names"
}

# The deploy switch goes on only when both environments are ready, so a run with --only cannot start a pipeline
# whose other half has no identity, no secrets or, for prod, no required reviewer.
switch_deploy_on_when_both_ready() {
  note "5. Switch the deploy workflow on (repository variable DEPLOY_ENABLED) once test and prod are both set up"
  if [ -n "$ONLY" ]; then
    if [ "$DRY_RUN" = 1 ]; then
      printf 'DRY-RUN  %s\n' "(with --only: switch on only if both GitHub environments already hold AZURE_CLIENT_ID and OWNER_DATABASE_URL)"
      note "   A dry run cannot look, so it does not switch the workflow on here."
      DEPLOY_SWITCHED_ON=0
      return 0
    fi
    local env
    for env in test prod; do
      if ! environment_has_its_secrets "$env"; then
        note "   Left off: the GitHub environment '${env}' is not set up yet. Run this script for it, and the switch goes on then."
        DEPLOY_SWITCHED_ON=0
        return 0
      fi
    done
  fi
  run gh variable set DEPLOY_ENABLED --body true --repo "$REPO"
  DEPLOY_SWITCHED_ON=1
}

switch_deploy_on_when_both_ready

note ""
if [ "$DEPLOY_SWITCHED_ON" = 1 ]; then
  note "Done. Merging to main now runs the deploy workflow: test first, then prod after you approve it in GitHub."
else
  note "Done. The deploy workflow stays off until both environments are set up."
fi
dry_run_footer
