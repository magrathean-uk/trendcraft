#!/usr/bin/env bash
# Sets up health alerting for the two web apps (Application Insights, availability tests, an action group, alert rules) and a monthly cost budget for the subscription.
# Run by hand after environments.sh; infra/README.md gives the order. Safe to run twice. teardown.sh --environments removes the budget and, with the group, everything else.
# Without it a web app could go down unnoticed, and spending could pass the limit without an email.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source-path=SCRIPTDIR source=lib.sh
source "$HERE/lib.sh"

BUDGET_AMOUNT=15

usage() {
  cat <<'USAGE'
Usage: PORTAL_ALERT_EMAIL=<address> monitoring.sh [--dry-run] [--only test|prod] [--skip-budget] <prefix>

  <prefix>        the same prefix environments.sh was run with
  --only          set up the health check for one web app
  --skip-budget   do not create or change the subscription budget
  --dry-run       print the commands and the request bodies without running anything

PORTAL_ALERT_EMAIL is read from your environment, written only to private temporary files, and never printed.
It receives the health alerts and the budget alerts. Safe to run twice.
USAGE
  exit 2
}

ONLY="" PREFIX="" SKIP_BUDGET=0
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY_RUN=1 ;;
    --only) ONLY="${2:-}"; shift; check_environment_name "$ONLY" ;;
    --skip-budget) SKIP_BUDGET=1 ;;
    -h | --help) usage ;;
    -*) fail "Unknown option $1" ;;
    *) [ -z "$PREFIX" ] || usage; PREFIX="$1" ;;
  esac
  shift
done
[ -n "$PREFIX" ] || usage
check_prefix "$PREFIX"
set_environment_names "$PREFIX"
if [ -n "$ONLY" ]; then ENVIRONMENTS=("$ONLY"); else ENVIRONMENTS=(test prod); fi

need_tool az
need_tool jq
need_az_login

if [ "$DRY_RUN" = 0 ] && [ -z "${PORTAL_ALERT_EMAIL:-}" ]; then
  fail "Set PORTAL_ALERT_EMAIL (the address that receives alerts) in your environment first."
fi
# A dry run never sees the real address, so it cannot print it; the request bodies show a placeholder instead.
if [ "$DRY_RUN" = 1 ]; then
  if [ -z "${PORTAL_ALERT_EMAIL:-}" ]; then
    note "Note: PORTAL_ALERT_EMAIL is not set here. A real run would stop until it is."
  fi
  PORTAL_ALERT_EMAIL="<alert-address>"
fi
# jq reads the address from the environment (env.PORTAL_ALERT_EMAIL), so it never appears on a command line.
export PORTAL_ALERT_EMAIL

register_providers() {
  note "1. Resource providers"
  local provider
  for provider in Microsoft.Insights Microsoft.OperationalInsights Microsoft.AlertsManagement Microsoft.Consumption; do
    ensure_provider "$provider"
  done
}

# Builds the template parameters (one entry per web app) in a private file.
write_template_parameters() {
  local environment host entries="[]"
  for environment in "${ENVIRONMENTS[@]}"; do
    capture host "$(app_name_for "$environment").azurewebsites.net" az webapp show --resource-group "$PORTAL_RG" --name "$(app_name_for "$environment")" --query defaultHostName --output tsv
    entries="$(jq -c --arg name "$environment" --arg host "$host" '. + [{name: $name, host: $host}]' <<<"$entries")"
  done
  PARAMETERS_FILE="$WORKDIR/monitoring-parameters.json"
  jq -n --arg prefix "$PREFIX" --arg location "$LOCATION" --argjson environments "$entries" '{
    "$schema": "https://schema.management.azure.com/schemas/2019-04-01/deploymentParameters.json#",
    contentVersion: "1.0.0.0",
    parameters: {
      prefix: {value: $prefix},
      location: {value: $location},
      alertEmail: {value: env.PORTAL_ALERT_EMAIL},
      environments: {value: $environments}
    }}' >"$PARAMETERS_FILE"
}

deploy_health_monitoring() {
  note "2. Application Insights, availability tests, action group, alert rules (one template: infra/monitoring.json)"
  note "   Creates, in resource group ${PORTAL_RG}:"
  note "     - Log Analytics workspace ${PORTAL_WORKSPACE} (pay per GB, 30 days, capped at 0.1 GB a day)"
  note "     - Application Insights ${PORTAL_INSIGHTS}, workspace-based; no SDK, so it only holds availability results"
  note "     - action group ${PORTAL_ACTION_GROUP}: one email to PORTAL_ALERT_EMAIL (not shown)"
  local environment
  for environment in "${ENVIRONMENTS[@]}"; do
    note "     - Standard test ${PREFIX}-${environment}-healthz: GET /healthz on the ${environment} app every 15 minutes from UK South, UK West,"
    note "       North Europe, West Europe and France Central; no redirects followed; must answer 200 and contain \"status\":\"ok\"; retries on; TLS checked"
    note "     - alert rule ${PREFIX}-${environment}-down: fires when the test fails from at least one location (retries make a single blip unlikely), emails the action group"
  done
  write_template_parameters
  if [ "$DRY_RUN" = 1 ]; then
    note "   Parameters that would be sent (the address is a placeholder here):"
    sed 's/^/   | /' "$PARAMETERS_FILE"
  fi
  run az deployment group create --resource-group "$PORTAL_RG" --name portal-monitoring \
    --template-file "$HERE/monitoring.json" --parameters "@$PARAMETERS_FILE" --output none
}

# The budget belongs to the subscription, not the resource group, so deleting the group does not remove it.
create_budget() {
  note "3. Budget: ${BUDGET_AMOUNT} a month (in the subscription's billing currency), emails at 50, 80 and 100 percent of actual spend"
  local start_date end_date
  start_date="$(date -u +%Y-%m-01T00:00:00Z)"
  end_date="$(($(date -u +%Y) + 2))-12-31T00:00:00Z"
  BUDGET_FILE="$WORKDIR/budget.json"
  jq -n --arg start "$start_date" --arg end "$end_date" --argjson amount "$BUDGET_AMOUNT" '
    def alert($percent): {enabled: true, operator: "GreaterThanOrEqualTo", threshold: $percent, thresholdType: "Actual", contactEmails: [env.PORTAL_ALERT_EMAIL]};
    {properties: {
      category: "Cost", amount: $amount, timeGrain: "Monthly",
      timePeriod: {startDate: $start, endDate: $end},
      notifications: {actual_50: alert(50), actual_80: alert(80), actual_100: alert(100)}
    }}' >"$BUDGET_FILE"
  if [ "$DRY_RUN" = 1 ]; then
    note "   Body that would be sent (the address is a placeholder here):"
    sed 's/^/   | /' "$BUDGET_FILE"
  fi
  run az rest --method put --output none \
    --url "https://management.azure.com/subscriptions/{subscriptionId}/providers/Microsoft.Consumption/budgets/${PORTAL_BUDGET}?api-version=2023-05-01" \
    --body "@$BUDGET_FILE"
}

register_providers
deploy_health_monitoring
if [ "$SKIP_BUDGET" = 0 ]; then
  create_budget
else
  note "3. Budget skipped (--skip-budget)."
fi

note ""
note "Check in the portal: Application Insights ${PORTAL_INSIGHTS} > Availability shows the tests; they report after the first deployment, since /healthz does not exist before."
note "To rehearse the alert (checks 7): point the test app's DATABASE_URL at a database that does not exist, wait up to 15 minutes, restore it."
dry_run_footer
