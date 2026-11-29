#!/usr/bin/env bash
# Runs one of the portal's database commands (migrate, reset or grant-staff) against the production database from this machine, as portal_owner.
# Run by hand: the first seed after the environment is built, "reset" to put the demo data back, "grant-staff" to name the staff user. infra/deploy.sh does every later migration;
# "migrate" here is only the first-seed bootstrap and refuses once the schema exists, so schema changes always go through deploy.sh.
# Without it every one of those would need a hand-made firewall rule and a hand-copied password.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
# shellcheck source-path=SCRIPTDIR source=lib.sh
source "$HERE/lib.sh"

PYTHON="${PYTHON:-python3}"

usage() {
  cat <<'USAGE'
Usage: database-command.sh [--dry-run] <prefix> prod <migrate|reset|grant-staff>

  migrate       the first seed only: it refuses once the database has a schema, because later migrations
                go through infra/deploy.sh, which runs them on every deployment
  reset         put the customer data back to snapshot 1; users, memberships and the audit log stay
  grant-staff   make one person staff; reads PORTAL_STAFF_TENANT_ID and PORTAL_STAFF_OBJECT_ID from your environment
  --dry-run     print the commands without running anything

Reads the portal_owner connection string from the Key Vault (never printed), opens the database firewall for this machine's address
for the length of the command, and closes it again. PYTHON must be the project's Python with the requirements installed.
USAGE
  exit 2
}

PREFIX="" GIVEN_ENVIRONMENT="" COMMAND=""
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY_RUN=1 ;;
    -h | --help) usage ;;
    -*) fail "Unknown option $1" ;;
    *)
      if [ -z "$PREFIX" ]; then PREFIX="$1"
      elif [ -z "$GIVEN_ENVIRONMENT" ]; then GIVEN_ENVIRONMENT="$1"
      elif [ -z "$COMMAND" ]; then COMMAND="$1"
      else usage; fi
      ;;
  esac
  shift
done
if [ -z "$PREFIX" ] || [ -z "$GIVEN_ENVIRONMENT" ] || [ -z "$COMMAND" ]; then usage; fi
check_prefix "$PREFIX"
check_environment_name "$GIVEN_ENVIRONMENT"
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

# The temporary firewall rule is closed however the script ends; its cleanup runs last, so a warning that it may
# still be open is the last line printed.
trap 'rm -rf "$WORKDIR"; firewall_rule_cleanup_on_exit' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM HUP

if [ "$COMMAND" = reset ]; then
  # Reset uses the same fictional email domain as the running app.
  capture PORTAL_DEMO_EMAIL_DOMAIN '' az webapp config appsettings list --resource-group "$PORTAL_RG" \
    --name "$(app_name_for "$ENVIRONMENT")" --query "[?name=='PORTAL_DEMO_EMAIL_DOMAIN'].value | [0] || ''" --output tsv
  export PORTAL_DEMO_EMAIL_DOMAIN
fi

SERVER="$(server_name_for "$ENVIRONMENT")"
note "1. Open the ${ENVIRONMENT} database firewall for this machine (temporary rule)"
open_database_for_this_machine "$SERVER"

note "2. Read the portal_owner connection string for ${ENVIRONMENT} from the vault (not shown)"
capture OWNER_URL "postgresql://portal_owner:password@host:5432/portal" az keyvault secret show --vault-name "$PORTAL_VAULT" --name "${ENVIRONMENT}-owner-url" --query value --output tsv

# Schema changes belong to infra/deploy.sh. By hand, the database may only be migrated once: the first seed.
refuse_migration_once_schema_exists() {
  if [ "$COMMAND" != migrate ]; then
    return 0
  fi
  if [ "$DRY_RUN" = 1 ]; then
    printf 'DRY-RUN  %s\n' "(stop here if the database already has a schema_migrations table with any row: later migrations go through infra/deploy.sh)"
    return 0
  fi
  local applied
  applied="$("$PYTHON" -c 'import os, psycopg
with psycopg.connect(os.environ["OWNER_DATABASE_URL"], connect_timeout=8) as conn:
    if conn.execute("SELECT to_regclass(%s)", ["public.schema_migrations"]).fetchone()[0] is None:
        print(0)
    else:
        print(conn.execute("SELECT count(*) FROM schema_migrations").fetchone()[0])')" || fail "Could not read the migration history."
  if [ "$applied" != 0 ]; then
    fail "The database already has its schema (${applied} migrations applied). By hand it is migrated only once, as the first seed. Later migrations go through infra/deploy.sh."
  fi
  note "   The database has no schema yet: this is the first seed, the one hand migration (infra/README.md, First build)."
}

note "3. Run: python -m app.cli ${COMMAND}"
(
  export OWNER_DATABASE_URL="$OWNER_URL"
  wait_for_database "$OWNER_URL"
  refuse_migration_once_schema_exists
  cd "$ROOT"
  if [ "$DRY_RUN" = 1 ]; then
    printf 'DRY-RUN  %s\n' "$(show_command "$PYTHON" -m app.cli "$COMMAND")"
  else
    # Its own summary line is shown; any error text passes through redact (it could name the host or address).
    run_redacted "python -m app.cli ${COMMAND}" "$PYTHON" -m app.cli "$COMMAND"
  fi
)

note "4. Close the temporary firewall rule"
close_database_for_this_machine "$SERVER"
dry_run_footer
