# Shared helpers for the infra scripts: dry-run mode, quiet az calls, and hiding of IDs in any error text.
# Sourced by app-registration.sh, experiment.sh and teardown.sh; it is not run on its own.
# Without it each script would repeat this code, and one of them could forget to hide account or tenant IDs.

# shellcheck shell=bash

# Settings: error text only, no colour, no telemetry. Output formats are set per command.
export AZURE_CORE_ONLY_SHOW_ERRORS=true
export AZURE_CORE_COLLECT_TELEMETRY=false
export AZURE_CORE_NO_COLOR=true

DRY_RUN=0
UUID_REGEX='[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}'

# Files holding secrets are created private and removed when the script ends.
umask 077
WORKDIR="$(mktemp -d)"
trap 'rm -rf "$WORKDIR"' EXIT

note() { printf '%s\n' "$*"; }

fail() {
  printf 'ERROR: %s\n' "$*" >&2
  exit 1
}

# Replaces anything that looks like an account, tenant or subscription ID.
hide_ids() { sed -E "s/${UUID_REGEX}/<id-hidden>/g"; }

# Prints a command so it can be read and copied. It never holds a secret: secrets travel in files.
show_command() {
  local word out=""
  for word in "$@"; do
    if [[ "$word" =~ ^[A-Za-z0-9_@%+=:,./{}-]+$ ]]; then
      out+=" $word"
    elif [[ "$word" =~ [\"\$\`\\!] ]]; then
      out+=" '${word//\'/\'\\\'\'}'"
    else
      out+=" \"$word\""
    fi
  done
  printf '%s\n' "${out# }"
}

# Runs a command that changes something. In dry-run it only prints the command.
# Standard output is thrown away (some az commands print every app setting, secrets included).
run() {
  if [ "$DRY_RUN" = 1 ]; then
    printf 'DRY-RUN  %s\n' "$(show_command "$@")"
    return 0
  fi
  "$@" >/dev/null 2> >(hide_ids >&2)
}

# Runs a command and keeps what it prints in a variable (never echoed).
# In dry-run it prints the command and stores the placeholder instead.
#   capture VARIABLE PLACEHOLDER command...
capture() {
  local variable="$1" placeholder="$2"
  shift 2
  if [ "$DRY_RUN" = 1 ]; then
    printf 'DRY-RUN  %s\n' "$(show_command "$@")"
    printf -v "$variable" '%s' "$placeholder"
    return 0
  fi
  local output
  output="$("$@" 2> >(hide_ids >&2))" || fail "A lookup failed (${1:-} ${2:-})."
  printf -v "$variable" '%s' "$output"
}

need_tool() {
  command -v "$1" >/dev/null 2>&1 || fail "$1 is required but not installed."
}

# Real runs need a signed-in az. The check prints nothing.
need_az_login() {
  if [ "$DRY_RUN" = 1 ]; then
    return 0
  fi
  az account show --output none 2>/dev/null || fail "az is not signed in. Sign in first (az login)."
}

check_prefix() {
  [[ "$1" =~ ^[a-z][a-z0-9-]{2,14}$ ]] || fail "The prefix must be 3 to 15 characters: lower-case letters, digits, hyphens, starting with a letter."
}

# Resource names, all built from the short prefix. The scripts that source this file use them.
# shellcheck disable=SC2034
set_names_from_prefix() {
  RG="$1-exp-rg"
  PLAN="$1-exp-plan"
  APP="$1-exp"
  REG_NAME="$1-exp-signin"
}

dry_run_footer() {
  if [ "$DRY_RUN" = 1 ] && [ "${INFRA_NESTED:-0}" != 1 ]; then
    note ""
    note "Dry run: nothing was run, nothing was changed."
  fi
}
