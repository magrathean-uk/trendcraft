#!/usr/bin/env bash
# Runs one of the portal's database commands (migrate, reset or grant-staff) against the test or prod database from this machine, as portal_owner.
# Run by hand: the first seed after the environments are built, "reset" after a demo, "grant-staff" to name the staff user. The pipeline does its own migrations.
# Without it every one of those would need a hand-made firewall rule and a hand-copied password.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
# shellcheck source=lib.sh
source "$HERE/lib.sh"

PYTHON="${PYTHON:-python3}"

usage() {
  cat <<'USAGE'
Usage: database-command.sh [--dry-run] <prefix> <test|prod> <migrate|reset|grant-staff>

  migrate       apply any migrations not yet applied (the pipeline does this on every deploy)
  reset         put the customer data back to snapshot 1; users, memberships and the audit log stay
  grant-staff   make one person staff; reads PORTAL_STAFF_TENANT_ID and PORTAL_STAFF_OBJECT_ID from your environment
  --dry-run     print the commands without running anything

Reads the portal_owner connection string from the Key Vault (never printed), opens the database firewall for this machine's address
for the length of the command, and closes it again. PYTHON must be the project's Python with the requirements installed.
USAGE
  exit 2
}

PREFIX="" ENVIRONMENT="" COMMAND=""
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY_RUN=1 ;;
    -h | --help) usage ;;
    -*) fail "Unknown option $1" ;;
    *)
      if [ -z "$PREFIX" ]; then PREFIX="$1"
      elif [ -z "$ENVIRONMENT" ]; then ENVIRONMENT="$1"
      elif [ -z "$COMMAND" ]; then COMMAND="$1"
      else usage; fi
      ;;
  esac
  shift
done
if [ -z "$PREFIX" ] || [ -z "$ENVIRONMENT" ] || [ -z "$COMMAND" ]; then usage; fi
check_prefix "$PREFIX"
check_environment_name "$ENVIRONMENT"
case "$COMMAND" in
  migrate | reset | grant-staff) ;;
  *) fail "The command must be migrate, reset or grant-staff." ;;
esac
set_environment_names "$PREFIX"

need_tool az
need_tool curl
need_az_login
if [ "$DRY_RUN" = 0 ]; then
  "$PYTHON" -c 'import psycopg' 2>/dev/null || fail "PYTHON must be a Python with psycopg installed (the project's venv)."
  if [ "$COMMAND" = "grant-staff" ] && { [ -z "${PORTAL_STAFF_TENANT_ID:-}" ] || [ -z "${PORTAL_STAFF_OBJECT_ID:-}" ]; }; then
    fail "Set PORTAL_STAFF_TENANT_ID and PORTAL_STAFF_OBJECT_ID in your environment first."
  fi
fi

trap 'remove_temporary_firewall_rule; rm -rf "$WORKDIR"' EXIT

SERVER="$(server_name_for "$ENVIRONMENT")"
note "1. Open the ${ENVIRONMENT} database firewall for this machine (temporary rule)"
open_database_for_this_machine "$SERVER"

note "2. Read the portal_owner connection string for ${ENVIRONMENT} from the vault (not shown)"
capture OWNER_URL "postgresql://portal_owner:password@host:5432/portal" az keyvault secret show --vault-name "$PORTAL_VAULT" --name "${ENVIRONMENT}-owner-url" --query value --output tsv

note "3. Run: python -m app.cli ${COMMAND}"
(
  export OWNER_DATABASE_URL="$OWNER_URL"
  wait_for_database "$OWNER_URL"
  cd "$ROOT"
  if [ "$DRY_RUN" = 1 ]; then
    printf 'DRY-RUN  %s\n' "$(show_command "$PYTHON" -m app.cli "$COMMAND")"
  else
    # Run directly so the command's own summary line is shown (it holds no secret).
    "$PYTHON" -m app.cli "$COMMAND" 2> >(hide_ids >&2)
  fi
)

note "4. Close the temporary firewall rule"
close_database_for_this_machine "$SERVER"
dry_run_footer
