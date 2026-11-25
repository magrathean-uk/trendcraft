#!/usr/bin/env bash
# What it is for: one command that builds a fresh local database and runs every check and test suite, with no cloud resource.
# What uses it: people before each commit, and the pipeline on every pull request.
# What would break without it: each suite would need its own setup steps, and a skipped one would go unnoticed.
#
# Settings it reads (all optional):
#   PYTHON              the Python with requirements-dev.txt installed (default: python3 on PATH)
#   ADMIN_DATABASE_URL  a superuser login used only to create roles and databases (default: local socket)
#   CHECK_DATABASE      name of the throwaway database for the build check (default: portal_check)

set -euo pipefail
cd "$(dirname "$0")"

PYTHON="${PYTHON:-python3}"
export ADMIN_DATABASE_URL="${ADMIN_DATABASE_URL:-postgresql:///postgres}"
CHECK_DATABASE="${CHECK_DATABASE:-portal_check}"

step() { printf '\n== %s\n' "$1"; }

new_password() { "$PYTHON" -c 'import secrets; print(secrets.token_urlsafe(24))'; }

database_url_for() {
  # $1 role, $2 password: the admin URL with this role, password and the check database.
  "$PYTHON" -c 'import sys; from psycopg.conninfo import make_conninfo; print(make_conninfo(sys.argv[1], user=sys.argv[2], password=sys.argv[3], dbname=sys.argv[4]))' \
    "$ADMIN_DATABASE_URL" "$1" "$2" "$CHECK_DATABASE"
}

drop_check_database() {
  "$PYTHON" -c 'import sys, psycopg; from psycopg import sql
with psycopg.connect(sys.argv[1], autocommit=True) as c:
    c.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(sys.argv[2])))' \
    "$ADMIN_DATABASE_URL" "$CHECK_DATABASE"
}

database_checks() {
  step "Fresh database: bootstrap, migrate, load snapshot 1"
  drop_check_database
  DATABASE_URL="$(database_url_for portal_app "$(new_password)")"
  OWNER_DATABASE_URL="$(database_url_for portal_owner "$(new_password)")"
  export DATABASE_URL OWNER_DATABASE_URL
  "$PYTHON" -m app.cli bootstrap
  "$PYTHON" -m app.cli migrate
  "$PYTHON" -m app.cli reset

  step "Migrate again: nothing new to apply"
  "$PYTHON" -m app.cli migrate

  step "Build check against the migrated database"
  "$PYTHON" -m checks.build_check
}

test_suites() {
  step "Test suites (each run makes and drops its own database)"
  unset DATABASE_URL OWNER_DATABASE_URL
  "$PYTHON" -m pytest -q tests
}

trap drop_check_database EXIT

database_checks
test_suites
# Later suites: write a function like test_suites above and call it here.

step "All checks passed"
