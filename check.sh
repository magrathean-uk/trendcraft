#!/usr/bin/env bash
# What it is for: one command that builds a fresh local database and runs every check and test suite, with no cloud resource.
# What uses it: people before each commit and before each deployment with infra/deploy.sh; it is the project's only gate.
# What would break without it: each suite would need its own setup steps, and a skipped one would go unnoticed.
#
# Settings it reads (all optional):
#   PYTHON              a Python with requirements-dev.txt installed (default: .venv in this folder,
#                       created and filled on first run from python3.13 or python3)
#   ADMIN_DATABASE_URL  a superuser login used only to create roles and databases (default: local socket)
#   CHECK_DATABASE      name of the throwaway database for the build check (default: portal_check;
#                       must start with portal_check, because it is dropped on every run)
#
# ./check.sh --quick skips the browser design suite (about six minutes on three engines).

set -euo pipefail
cd "$(dirname "$0")"

step() { printf '\n== %s\n' "$1"; }

stop() { printf '\ncheck.sh stopped: %s\n' "$1" >&2; exit 1; }

prepare_python() {
  # Use PYTHON if given; otherwise make (once) and reuse a private environment in .venv, ignored by git.
  if [ -n "${PYTHON:-}" ]; then return; fi
  if [ ! -x .venv/bin/python ]; then
    local base
    base="$(command -v python3.13 || command -v python3 || true)"
    [ -n "$base" ] || stop "Python 3.13 is not installed. Install it, then run ./check.sh again."
    "$base" -c 'import sys; sys.exit(sys.version_info < (3, 12))' \
      || stop "Python 3.12 or later is needed; $base is older. Install Python 3.13, then run ./check.sh again."
    step "First run: creating .venv and installing requirements-dev.txt"
    "$base" -m venv .venv
  fi
  PYTHON=.venv/bin/python
  if ! "$PYTHON" -c 'import psycopg, fastapi, pytest' 2>/dev/null \
     || [ requirements-dev.txt -nt .venv/.installed ] || [ requirements.txt -nt .venv/.installed ]; then
    "$PYTHON" -m pip install --quiet --disable-pip-version-check -r requirements-dev.txt
    touch .venv/.installed
  fi
}

javascript_checks() {
  step "JavaScript type check"
  command -v npm >/dev/null 2>&1 || stop "Node.js and npm are required for the JavaScript type check."
  npm exec --yes --prefer-offline --ignore-scripts --no-audit --no-fund \
    --package=typescript@5.9.3 -- tsc --project jsconfig.json
}

export ADMIN_DATABASE_URL="${ADMIN_DATABASE_URL:-postgresql:///postgres}"
CHECK_DATABASE="${CHECK_DATABASE:-portal_check}"
# check.sh drops and recreates this database, so it refuses any name that could be someone's real data.
case "$CHECK_DATABASE" in portal_check*) ;; *) stop "CHECK_DATABASE must start with portal_check; it is dropped on every run." ;; esac

check_database_server() {
  "$PYTHON" -c 'import sys, psycopg; psycopg.connect(sys.argv[1], connect_timeout=5).close()' "$ADMIN_DATABASE_URL" 2>/dev/null \
    || stop "cannot reach PostgreSQL at ADMIN_DATABASE_URL (default: the local socket). Start PostgreSQL 16 or later, for example 'brew services start postgresql@18', then run ./check.sh again."
}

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
  "$PYTHON" -m pytest -q tests --ignore=tests/test_design_browser.py
}

design_lint() {
  step "Design lint: raw values only in tokens.css"
  "$PYTHON" -m checks.design_lint
}

explain_it_pointers() {
  step "Explain-it pointers: each cited line range still holds what it names"
  "$PYTHON" -m checks.explain_it_pointers
}

design_browser_suite() {
  if [ "${QUICK:-0}" = 1 ]; then step "Browser design suite skipped (--quick)"; return; fi
  step "Browser design suite: Chromium, WebKit and Firefox at 390, 820 and 1440 px, light and dark"
  local log
  log="$(mktemp)"
  "$PYTHON" -m playwright install chromium firefox webkit >"$log" 2>&1 \
    || { cat "$log" >&2; rm -f "$log"; stop "the test browsers could not be installed (output above)."; }
  rm -f "$log"
  "$PYTHON" -m pytest -q tests/test_design_browser.py
}

# Stand-in az, gh and curl come first on PATH and write down every call; a dry run must make none.
# Needs jq and git; shellcheck is used when installed.
infra_scripts() {
  step "Infrastructure scripts: shellcheck, valid JSON, dry runs that call nothing, no secret on a command line"
  if command -v shellcheck >/dev/null 2>&1; then
    shellcheck -x --source-path=SCRIPTDIR infra/*.sh check.sh
  else
    printf 'shellcheck is not installed; that part is skipped (brew install shellcheck).\n'
  fi
  jq empty infra/monitoring.json infra/authsettings.json
  local stubs calls tool
  stubs="$(mktemp -d)"; calls="$stubs/calls.log"; : >"$calls"
  for tool in az gh curl; do
    printf '#!/bin/sh\necho "%s $*" >> "%s"\nexit 1\n' "$tool" "$calls" >"$stubs/$tool"
    chmod +x "$stubs/$tool"
  done
  (
    export PATH="$stubs:$PATH"
    unset PORTAL_PREFIX
    infra/environments.sh --dry-run cidry >/dev/null
    infra/monitoring.sh --dry-run cidry >/dev/null
    infra/sign-in.sh --dry-run cidry >/dev/null
    infra/database-command.sh --dry-run cidry test migrate >/dev/null
    infra/database-command.sh --dry-run cidry prod migrate >/dev/null
    infra/teardown.sh --environments cidry >/dev/null
    infra/demo-accounts-cleanup.sh one@example.invalid two@example.invalid >/dev/null
    # deploy.sh refuses anything but a clean main, so its dry runs can only be checked there.
    if [ "$(git symbolic-ref --quiet --short HEAD || true)" = main ] && [ -z "$(git status --porcelain)" ]; then
      infra/deploy.sh --dry-run test >/dev/null
      infra/deploy.sh --dry-run prod >/dev/null
    else
      printf 'deploy.sh dry runs skipped: they need a clean main checkout.\n'
    fi
  ) || { rm -rf "$stubs"; stop "an infrastructure dry run failed (output above)."; }
  if [ -s "$calls" ]; then
    cat "$calls" >&2; rm -rf "$stubs"; stop "an infrastructure dry run called a real tool (listed above)."
  fi
  rm -rf "$stubs"
  if PORTAL_ALERT_EMAIL=real-address@example.invalid infra/monitoring.sh --dry-run cidry | grep -q real-address@example.invalid; then
    stop "a monitoring dry run printed the real alert address."
  fi
  if grep -nE -- '--admin-password "\$|sys\.argv' infra/*.sh; then
    stop "an infrastructure script puts a secret on a command line (above)."
  fi
}

QUICK=0
[ "${1:-}" = "--quick" ] && QUICK=1

javascript_checks
prepare_python
check_database_server
trap drop_check_database EXIT

database_checks
design_lint
explain_it_pointers
infra_scripts
test_suites
design_browser_suite
# Later suites: write a function like test_suites above and call it here.

step "All checks passed"
