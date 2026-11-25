#!/usr/bin/env bash
# Signs the two demo accounts out everywhere, then deletes them from the directory. Takes exactly two user principal names; a dry run unless you pass --yes.
# Run by hand after the demo; it never runs from a pipeline. The portal keeps only a tenant ID and object ID per person, so nothing else needs cleaning there.
# Without it the two demo logins (and any Temporary Access Pass issued for them) would stay valid after the demo.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
source "$HERE/lib.sh"

usage() {
  cat <<'USAGE'
Usage: demo-accounts-cleanup.sh [--yes] <user-principal-name-1> <user-principal-name-2>

  Revokes every sign-in session of the two accounts, then deletes both accounts.
  --yes       actually do it. Without it this is a dry run and changes nothing.
  --dry-run   explicit dry run (the default); wins over --yes

Needs az signed in as a Global Administrator of the tenant the accounts live in.
Refuses to touch the account you are signed in as, and refuses anything but exactly two names.
Deleted accounts can be restored from the directory's recycle bin for 30 days.
USAGE
  exit 2
}

DRY_RUN=1
WANT_YES=0 FORCE_DRY=0
ACCOUNTS=()
while [ $# -gt 0 ]; do
  case "$1" in
    --yes) WANT_YES=1 ;;
    --dry-run) FORCE_DRY=1 ;;
    -h | --help) usage ;;
    -*) fail "Unknown option $1" ;;
    *) ACCOUNTS+=("$1") ;;
  esac
  shift
done
[ "${#ACCOUNTS[@]}" -eq 2 ] || usage
[ "${ACCOUNTS[0]}" != "${ACCOUNTS[1]}" ] || fail "Name two different accounts."
for account in "${ACCOUNTS[@]}"; do
  [[ "$account" =~ ^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+$ ]] || fail "'$account' does not look like a user principal name."
done
if [ "$WANT_YES" = 1 ] && [ "$FORCE_DRY" = 0 ]; then DRY_RUN=0; fi

need_tool az
need_az_login

# Looks the account up (its ID is kept in memory and never printed) and refuses the signed-in account.
check_account() {
  local account="$1" signed_in
  note "Account ${account}"
  capture ACCOUNT_ID "<object-id>" az ad user show --id "$account" --query id --output tsv
  capture signed_in "<your-user-principal-name>" az ad signed-in-user show --query userPrincipalName --output tsv
  if [ "$DRY_RUN" = 0 ] && [ "$(printf '%s' "$signed_in" | tr '[:upper:]' '[:lower:]')" = "$(printf '%s' "$account" | tr '[:upper:]' '[:lower:]')" ]; then
    fail "${account} is the account you are signed in as. Refusing."
  fi
}

revoke_and_delete() {
  local account="$1"
  check_account "$account"
  note "   1. Revoke every refresh token and session cookie issued to it"
  run az rest --method post --output none \
    --url "https://graph.microsoft.com/v1.0/users/${ACCOUNT_ID}/revokeSignInSessions"
  note "   2. Delete the account"
  run az ad user delete --id "$ACCOUNT_ID"
}

# Both are checked before anything is changed, so a typo in the second name cannot leave the first half-done.
for account in "${ACCOUNTS[@]}"; do
  check_account "$account" >/dev/null
done
if [ "$DRY_RUN" = 1 ]; then
  note "A real run first checks that both accounts exist and that neither is the one you are signed in as."
else
  note "Both accounts exist and neither is yours."
fi
for account in "${ACCOUNTS[@]}"; do
  revoke_and_delete "$account"
done

note ""
if [ "$DRY_RUN" = 1 ]; then
  note "Dry run: nothing was run, nothing was changed. Add --yes to revoke and delete."
else
  note "Done. Access tokens already issued can work for up to an hour; no new sign-in is possible."
fi
