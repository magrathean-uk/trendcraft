#!/usr/bin/env bash
# Sets the monthly cost budget for the Azure subscription, with emails at 50, 80 and 100 percent of actual spend.
# Run by hand after environments.sh; infra/README.md gives the order. Safe to run twice. teardown.sh --delete-production removes the budget along with everything else.
# Without it spending could pass the limit without an email.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source-path=SCRIPTDIR source=lib.sh
source "$HERE/lib.sh"

BUDGET_AMOUNT=15

usage() {
  cat <<'USAGE'
Usage: PORTAL_ALERT_EMAIL=<address> budget.sh [--dry-run] <prefix>

  <prefix>        the same prefix environments.sh was run with
  --dry-run       print the commands and the request body without running anything

PORTAL_ALERT_EMAIL is read from your environment, written only to a private temporary file, and never printed.
It receives the budget alerts. Safe to run twice.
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
need_az_login

if [ "$DRY_RUN" = 0 ] && [ -z "${PORTAL_ALERT_EMAIL:-}" ]; then
  fail "Set PORTAL_ALERT_EMAIL (the address that receives alerts) in your environment first."
fi
# A dry run never sees the real address, so it cannot print it; the request body shows a placeholder instead.
if [ "$DRY_RUN" = 1 ]; then
  if [ -z "${PORTAL_ALERT_EMAIL:-}" ]; then
    note "Note: PORTAL_ALERT_EMAIL is not set here. A real run would stop until it is."
  fi
  PORTAL_ALERT_EMAIL="<alert-address>"
fi
# jq reads the address from the environment (env.PORTAL_ALERT_EMAIL), so it never appears on a command line.
export PORTAL_ALERT_EMAIL

# The budget belongs to the subscription, not the resource group, so deleting the group does not remove it.
create_budget() {
  note "1. Resource provider Microsoft.Consumption (registered only if it is not already)"
  ensure_provider Microsoft.Consumption

  note "2. Budget: ${BUDGET_AMOUNT} a month (in the subscription's billing currency), emails at 50, 80 and 100 percent of actual spend"
  local start_date end_date body="$WORKDIR/budget.json"
  start_date="$(date -u +%Y-%m-01T00:00:00Z)"
  end_date="$(($(date -u +%Y) + 2))-12-31T00:00:00Z"
  jq -n --arg start "$start_date" --arg end "$end_date" --argjson amount "$BUDGET_AMOUNT" '
    def alert($percent): {enabled: true, operator: "GreaterThanOrEqualTo", threshold: $percent, thresholdType: "Actual", contactEmails: [env.PORTAL_ALERT_EMAIL]};
    {properties: {
      category: "Cost", amount: $amount, timeGrain: "Monthly",
      timePeriod: {startDate: $start, endDate: $end},
      notifications: {actual_50: alert(50), actual_80: alert(80), actual_100: alert(100)}
    }}' >"$body"
  if [ "$DRY_RUN" = 1 ]; then
    note "   Body that would be sent (the address is a placeholder here):"
    sed 's/^/   | /' "$body"
  fi
  run az rest --method put --output none \
    --url "https://management.azure.com/subscriptions/{subscriptionId}/providers/Microsoft.Consumption/budgets/${PORTAL_BUDGET}?api-version=2023-05-01" \
    --body "@$body"
}

create_budget
dry_run_footer
