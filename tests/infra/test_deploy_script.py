# What it is for: runs infra/deploy.sh for real against stand-in az, curl, python and sleep commands in a throwaway clone, to prove the checked-commit rule, the pinned commit, the version proof, the clean upload, the stop and recovery paths, the firewall cleanup and the hiding of names and addresses.
# What uses it: pytest, through check.sh (no cloud resource and no network is touched).
# What would break without it: a commit that was never checked could ship, a moving main could ship other files than the commit reported, a site running old code could pass post-deployment verification, or a failed cleanup could leave a firewall rule open unnoticed.

import os
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
PREFIX = "demo"
PROD_APP = f"{PREFIX}-prod"

pytestmark = pytest.mark.skipif(
    any(shutil.which(tool) is None for tool in ("bash", "git", "jq", "zip", "unzip", "tar")),
    reason="needs bash, git, jq, zip, unzip and tar",
)

# Every stand-in writes what it was asked to do into calls.log in the state folder.
AZ = r"""#!/bin/bash
state="$STUB_STATE"
echo "az $*" >>"$state/calls.log"
value_of() { local want="$1"; shift; while [ $# -gt 0 ]; do [ "$1" = "$want" ] && { echo "$2"; return; }; shift; done; }
case "$*" in
  "account show"*) exit 0 ;;
  "keyvault secret show"*)
    if [ -n "${STUB_MOVE_MAIN:-}" ]; then
      (cd "$STUB_MOVE_MAIN" && echo B >marker.txt && echo "# changed on B" >>requirements.txt && git commit -qam "B") >/dev/null
    fi
    echo "postgresql://portal_owner:s3cret-pass@demo-prod-pg.postgres.database.azure.com:5432/portal?sslmode=require"
    exit 0 ;;
  "postgres flexible-server firewall-rule create"*)
    if [ -n "${STUB_CREATE_INTERRUPTED:-}" ]; then
      # Azure accepted it, but the command failed before saying so; the rule shows up on a later listing.
      echo 0 >"$state/rule-pending"
      echo "ERROR: timed out talking to demo-prod-pg in demo-rg for 203.0.113.7" >&2
      exit 1
    fi
    touch "$state/rule"; exit 0 ;;
  "postgres flexible-server firewall-rule list"*)
    if [ -f "$state/rule-pending" ]; then
      seen=$(( $(cat "$state/rule-pending") + 1 ))
      if [ "$seen" -ge 2 ]; then rm -f "$state/rule-pending"; touch "$state/rule"; else echo "$seen" >"$state/rule-pending"; fi
    fi
    [ -f "$state/rule" ] && echo deploy-from-this-machine
    exit 0 ;;
  "postgres flexible-server firewall-rule delete"*)
    # STUB_LOCK_DIR: record whether the deployment lock is still held at the moment the rule is deleted.
    if [ -n "${STUB_LOCK_DIR:-}" ]; then
      if [ -d "$STUB_LOCK_DIR" ]; then echo "lock-held-at-rule-delete" >>"$state/calls.log"; else echo "lock-free-at-rule-delete" >>"$state/calls.log"; fi
    fi
    if [ -n "${STUB_DELETE_FAILS:-}" ]; then
      echo "ERROR: (ServerBusy) demo-prod-pg in resource group demo-rg (demo-prod-pg.postgres.database.azure.com, 203.0.113.7) is busy" >&2
      exit 1
    fi
    rm -f "$state/rule"; exit 0 ;;
  "webapp show"*) printf '%s\n' "${STUB_PRE_STOP_STATE:-Running}"; exit 0 ;;
  "webapp stop"*)
    touch "$state/app-stopped"
    [ -z "${STUB_STOP_ACK_LOST:-}" ] || exit 27
    exit 0 ;;
  "webapp start"*) rm -f "$state/app-stopped"; exit 0 ;;
  "webapp deploy"*)
    [ -n "${STUB_DEPLOY_FAILS:-}" ] && { echo "ERROR: upload to demo-prod failed" >&2; exit 1; }
    # The site runs what the zip holds: its /healthz then reports the zip's build-commit.txt.
    cp "$(value_of --src-path "$@")" "$state/uploaded.zip"
    unzip -p "$state/uploaded.zip" build-commit.txt >"$state/build-$(value_of --name "$@")" 2>/dev/null || true
    exit 0 ;;
  "webapp config appsettings list"*)
    if [[ "$*" == *PORTAL_OWNER_AUTH* ]]; then
      env="$(value_of --name "$@")"; env="${env#demo-}"
      if [ -n "${STUB_BAD_REFERENCE:-}" ]; then echo wrong; else echo "@Microsoft.KeyVault(VaultName=demo-kv;SecretName=${env}-owner-auth)"; fi
      exit 0
    fi
    if [ -n "${STUB_BUILD_ON:-}" ]; then printf 'true\nfalse\n'; else printf 'false\nfalse\n'; fi
    exit 0 ;;
  "webapp config appsettings set"*)
    v="$(value_of --settings "$@")"; echo "${v#APP_VERSION=}" >"$state/version-$(value_of --name "$@")"; exit 0 ;;
  "rest"*)
    if [[ "$*" == *configreferences/appsettings/PORTAL_OWNER_AUTH* ]]; then printf '%s\n' "${STUB_REFERENCE_STATUS:-Resolved}"
    elif [ -n "${STUB_OWNER_BAD_CONFIG:-}" ]; then printf 'False\tFalse\tAllowAnonymous\tFalse\n'
    elif [[ "${STUB_OWNER_RESPONSE:-}" == owner* ]]; then printf 'True\tFalse\tAllowAnonymous\tTrue\n'
    else printf 'True\tTrue\tRedirectToLoginPage\n'; fi
    exit 0 ;;
esac
exit 0
"""

CURL = r"""#!/bin/bash
state="$STUB_STATE"
echo "curl $*" >>"$state/calls.log"
out="" url="" headers=""
while [ $# -gt 0 ]; do
  case "$1" in -o) out="$2"; shift ;; -D) headers="$2"; shift ;; https://*) url="$1" ;; esac
  shift
done
host="${url#https://}"; host="${host%%/*}"; app="${host%.azurewebsites.net}"
case "$url" in
  https://api.ipify.org*) echo 203.0.113.7 ;;
  */healthz)
    # Like the app: the running code's build-commit.txt wins; without one, the APP_VERSION setting.
    # STUB_SERVED_BUILD is a site that ignores the upload and runs another build (an old oryx-manifest.toml).
    if [ -n "${STUB_SERVED_BUILD:-}" ]; then version="${STUB_SERVED_BUILD:0:7}"
    elif [ -s "$state/build-$app" ]; then version="$(cut -c1-7 "$state/build-$app")"
    else version="$(cat "$state/version-$app" 2>/dev/null || echo old1234)"; fi
    printf '{"status":"ok","sync_age_s":%s,"version":"%s"}' "${STUB_SYNC_AGE:-12}" "$version" >"$out"
    printf 200 ;;
  */orders)
    case "${STUB_OWNER_RESPONSE:-}" in
      owner) [ -z "$headers" ] || printf 'HTTP/1.1 401 Unauthorized\r\nX-Portal-Authentication: sign-in-required\r\n\r\n' >"$headers"; printf '401 \n' ;;
      generic-401) [ -z "$headers" ] || printf 'HTTP/1.1 401 Unauthorized\r\n\r\n' >"$headers"; printf '401 \n' ;;
      wrong-marker) [ -z "$headers" ] || printf 'HTTP/1.1 401 Unauthorized\r\nX-Portal-Authentication: other\r\n\r\n' >"$headers"; printf '401 \n' ;;
      anonymous-200) printf '200 \n' ;;
      owner-unavailable) printf '503 \n' ;;
      *) if [ "$app" = "$STUB_NO_REDIRECT_APP" ]; then printf '200 \n'
         else printf '302 https://%s/.auth/login/aad?post_login_redirect_uri=%%2F\n' "$host"; fi ;;
    esac ;;
esac
exit 0
"""

# The project's Python: answers the import and connection probes, records which files it migrated from.
PYTHON = r"""#!/bin/bash
state="$STUB_STATE"
echo "python $* (in $PWD)" >>"$state/calls.log"
if [ "$1" = -c ] && [[ "$2" == *"public.schema_migrations"* ]]; then
  if [ -f "$state/ledger-read" ]; then phase=after; else phase=before; touch "$state/ledger-read"; fi
  [ "${STUB_LEDGER_FAIL:-}" != "$phase" ] || exit 1
  if [ -f "$state/earlier-migration-committed" ]; then echo '["old", "new"]'; else echo '["old"]'; fi
  exit 0
fi
[ "$1" = -c ] && exit 0
if [ "$1 $2" = "-m app.cli" ]; then
  cp marker.txt "$state/migrated-marker.txt"
  if [ -n "${STUB_MIGRATE_FAILS:-}" ]; then
    [ -z "${STUB_PARTIAL_MIGRATION:-}" ] || touch "$state/earlier-migration-committed"
    echo 'psycopg.OperationalError: connection to server at "demo-prod-pg.postgres.database.azure.com" (203.0.113.9), port 5432 failed (postgresql://portal_owner:s3cret-pass@demo-prod-pg.postgres.database.azure.com/portal)' >&2
    exit 1
  fi
  echo "Nothing to migrate."
fi
exit 0
"""

# build-zip.sh's pip: makes the package folders it checks for and keeps the requirements file it was given.
PYTHON3 = r"""#!/bin/bash
target="" req=""
while [ $# -gt 0 ]; do case "$1" in --target) target="$2"; shift ;; -r) req="$2"; shift ;; esac; shift; done
for p in gunicorn uvicorn_worker uvicorn fastapi psycopg; do mkdir -p "$target/$p"; done
cp "$req" "$STUB_STATE/requirements-used.txt"
"""

# rm, except that with STUB_RM_FAILS it cannot remove a scratch folder made by mktemp -d, and with STUB_RM_LOCK_FAILS it
# cannot remove the deployment lock.
RM = r"""#!/bin/bash
for last; do :; done
if [ -n "${STUB_RM_FAILS:-}" ] && [[ "$last" == */tmp.* ]]; then echo "rm: $last: Directory not empty" >&2; exit 1; fi
if [ -n "${STUB_RM_LOCK_FAILS:-}" ] && [[ "$last" == */portal-deploy.lock ]]; then echo "rm: $last: Permission denied" >&2; exit 1; fi
exec /bin/rm "$@"
"""

SLEEP = "#!/bin/bash\necho \"sleep $*\" >>\"$STUB_STATE/calls.log\"\n"

# Anything below must never appear in what a run prints: names built from the prefix, hosts, addresses, secrets.
FORBIDDEN = ["demo-", "203.0.113", "azure.com", "azurewebsites", "postgresql://", "s3cret"]


@pytest.fixture
def clone(tmp_path):
    """A one-commit main holding this checkout's infra scripts, a requirements file and a marker reading A."""
    repo = tmp_path / "repo"
    (repo / "infra").mkdir(parents=True)
    for script in (ROOT / "infra").glob("*.sh"):
        shutil.copy2(script, repo / "infra" / script.name)
    shutil.copy2(ROOT / "requirements.txt", repo / "requirements.txt")
    (repo / "marker.txt").write_text("A\n")
    git = ["git", "-C", str(repo)]
    subprocess.run([*git, "init", "-q", "-b", "main"], check=True)
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "A"], check=True, env=git_env())
    return repo


def git_env():
    return {
        **os.environ,
        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
        "GIT_CONFIG_GLOBAL": "/dev/null",
    }


def head(repo):
    return subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()


def deploy(clone, tmp_path, environment, *options, **stub):
    """Runs clone/infra/deploy.sh [options] <environment> for real against the stand-ins. Returns (exit code, output,
    calls). Unless the options name --checked-commit themselves, the commit at HEAD is named, as ./check.sh passing on
    it would be."""
    if not stub.pop("unchecked", False) and not any(option.startswith("--checked-commit") for option in options):
        options = (*options, "--checked-commit", head(clone))
    bin_dir, state = tmp_path / "bin", tmp_path / "state"
    for folder in (bin_dir, state):
        folder.mkdir(exist_ok=True)
    for name, body in {"az": AZ, "curl": CURL, "python": PYTHON, "python3": PYTHON3, "sleep": SLEEP, "rm": RM}.items():
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    (state / "calls.log").write_text("")
    if stub.get("pre_stop_state") == "Stopped":
        (state / "app-stopped").touch()
    env = {
        **git_env(),
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "PORTAL_PREFIX": PREFIX,
        "PYTHON": str(bin_dir / "python"),
        "STUB_STATE": str(state),
        "STUB_NO_REDIRECT_APP": "",
        **{f"STUB_{key.upper()}": str(value) for key, value in stub.items()},
    }
    done = subprocess.run(
        ["bash", str(clone / "infra" / "deploy.sh"), *options, *([environment] if environment else [])],
        cwd=clone, env=env, capture_output=False, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=120,
    )
    return done.returncode, done.stdout, (state / "calls.log").read_text().splitlines()


def calls_of(calls, words):
    return [line for line in calls if words in line]


def test_deploy_says_check_sh_must_have_passed_first(clone, tmp_path):
    code, out, _ = deploy(clone, tmp_path, "prod")
    assert code == 0, out
    assert out.splitlines()[0] == "Deploy to prod: ./check.sh must have passed on this commit. This script does not run it."


def test_deploy_checks_a_protected_page_when_the_home_page_is_public(clone, tmp_path):
    code, out, calls = deploy(clone, tmp_path, "prod")
    assert code == 0, out
    browser_checks = [line for line in calls if line.startswith("curl ") and "redirect_url" in line]
    assert len(browser_checks) >= 2
    assert all(line.endswith("/orders") for line in browser_checks)


@pytest.mark.parametrize("response,success", [
    ("owner", True),
    ("generic-401", False),
    ("wrong-marker", False),
    ("anonymous-200", False),
])
def test_deployment_requires_an_authenticated_boundary_in_owner_mode(clone, tmp_path, response, success):
    code, out, calls = deploy(clone, tmp_path, "prod", owner_response=response)
    assert (code == 0) is success, out
    if not success:
        assert not calls_of(calls, "webapp deploy")


def test_owner_marker_requires_the_expected_platform_configuration(clone, tmp_path):
    code, out, calls = deploy(clone, tmp_path, "prod", owner_response="owner", owner_bad_config=1)
    assert code != 0, out
    assert not calls_of(calls, "webapp deploy")


def test_a_stopped_owner_mode_app_is_not_assumed_to_guard_requests(clone, tmp_path):
    code, out, calls = deploy(clone, tmp_path, "prod", owner_response="owner-unavailable")
    assert code != 0, out
    assert "sign-in settings are not on and required" in out
    assert not calls_of(calls, "webapp deploy")


def test_a_checked_commit_deploys_prod_and_says_so(clone, tmp_path):
    sha = head(clone)
    code, out, calls = deploy(clone, tmp_path, "prod", "--checked-commit", sha)
    assert code == 0, out
    assert f"Check: ./check.sh was run and passed on commit {sha[:7]} (--checked-commit)." in out
    assert f"Commit {sha[:7]} is now live on prod." in out
    # The protections still run, in order: migration, sign-in check, clean upload, build-off check, post-deployment check.
    assert position(calls, "app.cli") < position(calls, "webapp deploy") < position(calls, "/healthz")
    assert calls_of(calls, "build_check") and calls_of(calls, "--clean true") and calls_of(calls, "/orders")
    assert calls_of(calls, "firewall-rule delete") and (tmp_path / "state" / f"build-{PROD_APP}").read_text() == sha + "\n"
    # The equals form is the same option.
    code, out, _ = deploy(clone, tmp_path, "prod", f"--checked-commit={sha}")
    assert code == 0, out


def test_a_real_run_without_a_checked_commit_is_refused_before_azure(clone, tmp_path):
    code, out, calls = deploy(clone, tmp_path, "prod", unchecked=True)
    assert code != 0 and "A real run needs --checked-commit" in out
    assert calls == [], "not one az, curl or python call"


def test_a_dry_run_needs_no_checked_commit(clone, tmp_path):
    code, out, _ = deploy(clone, tmp_path, "prod", "--dry-run", unchecked=True)
    assert code == 0, out
    assert "no --checked-commit given" in out and "Dry run: nothing was run" in out


@pytest.mark.parametrize("environment", ["test", "staging", "Prod"])
def test_prod_is_the_only_environment(clone, tmp_path, environment):
    code, out, calls = deploy(clone, tmp_path, environment)
    assert code != 0 and "The only environment is 'prod'" in out
    assert calls == []


def test_post_deployment_check_requires_a_numeric_sync_age(clone, tmp_path):
    code, out, calls = deploy(clone, tmp_path, "prod", sync_age="null")
    assert code != 0 and "numeric sync_age_s" in out
    assert calls_of(calls, "webapp deploy") and "is now live" not in out


def test_a_deployment_runs_every_check_in_order(clone, tmp_path):
    code, out, calls = deploy(clone, tmp_path, "prod")
    assert code == 0, out
    first = lambda words: position(calls, words)
    last = lambda words: max(i for i, line in enumerate(calls) if words in line)
    assert first("app.cli") < first("build_check") < first("/orders") < first("webapp deploy") < last("appsettings list") < first("/healthz")
    assert last("/orders") > first("/healthz"), "the protected page is checked again after the version"
    assert first("firewall-rule delete") < first("webapp deploy"), "the rule is closed before the upload"


def test_a_post_deployment_check_failure_stops_the_app_again(clone, tmp_path):
    sha = head(clone)
    code, out, calls = deploy(clone, tmp_path, "prod", "--stop-app", served_build="0123456789abcdef0123456789abcdef01234567")
    assert code != 0 and f"/healthz never reported version {sha[:7]}" in out
    stops = [i for i, line in enumerate(calls) if "webapp stop" in line]
    assert len(stops) == 2 and position(calls, "webapp deploy") < position(calls, "webapp start") < stops[1], "stopped, uploaded, started, stopped again"
    assert (tmp_path / "state" / "app-stopped").exists() and "must remain stopped" in out
    assert not (tmp_path / "state" / "rule").exists()


def test_a_site_that_does_not_require_sign_in_is_not_uploaded_to(clone, tmp_path):
    code, out, calls = deploy(clone, tmp_path, "prod", no_redirect_app=PROD_APP)
    assert code != 0 and "did not redirect" in out
    assert not calls_of(calls, "webapp deploy")
    assert calls_of(calls, "firewall-rule delete"), "the rule is still closed"


@pytest.mark.parametrize("given", ["short", "wrong", "upper", "garbage", "empty"])
def test_a_checked_commit_that_is_not_the_full_pinned_sha_is_refused_before_azure(clone, tmp_path, given):
    sha = head(clone)
    value = {"short": sha[:7], "wrong": "0" * 40, "upper": sha.upper(), "garbage": "x" * 40, "empty": ""}[given]
    code, out, calls = deploy(clone, tmp_path, "prod", "--checked-commit", value)
    assert code != 0 and "--checked-commit" in out
    assert calls == [], "not one az, curl or python call before the commit matched"


def test_a_checked_commit_flag_that_is_missing_or_given_twice_is_refused_before_azure(clone, tmp_path):
    sha = head(clone)
    # Nothing follows the flag at all.
    code, out, calls = deploy(clone, tmp_path, None, "prod", "--checked-commit")
    assert code != 0 and "--checked-commit needs the full commit SHA" in out and calls == []
    # The environment is swallowed as the value, so no environment is left.
    code, out, calls = deploy(clone, tmp_path, None, "--checked-commit", "prod")
    assert code != 0 and calls == []
    for options in (["--checked-commit", sha, "--checked-commit", sha],
                    ["--checked-commit", sha, f"--checked-commit={sha}"],
                    [f"--checked-commit={sha}", "--checked-commit", sha],
                    [f"--checked-commit={sha}", f"--checked-commit={sha}"]):
        code, out, calls = deploy(clone, tmp_path, "prod", *options)
        assert code != 0 and "Give --checked-commit once." in out, options
        assert calls == []


def test_a_checkout_whose_status_cannot_be_read_is_refused_before_azure(clone, tmp_path):
    (clone / ".git" / "index").write_bytes(b"not an index")
    code, out, calls = deploy(clone, tmp_path, "prod")
    assert code != 0 and "Could not read the checkout's status" in out
    assert calls == []


def test_untracked_files_are_found_even_when_git_is_set_to_hide_them(clone, tmp_path):
    subprocess.run(["git", "-C", str(clone), "config", "status.showUntrackedFiles", "no"], check=True)
    (clone / "stray.txt").write_text("not committed\n")
    code, out, calls = deploy(clone, tmp_path, "prod")
    assert code != 0 and "uncommitted or untracked changes" in out
    assert calls == []


def test_a_scratch_folder_that_will_not_be_removed_still_closes_the_firewall_rule_and_frees_the_lock(clone, tmp_path):
    code, out, calls = deploy(clone, tmp_path, "prod", migrate_fails=1, rm_fails=1)
    assert code != 0, out
    assert calls_of(calls, "firewall-rule delete")
    assert not (clone / ".git" / "portal-deploy.lock").exists()


def test_a_lock_that_cannot_be_removed_fails_a_deployment_that_otherwise_succeeded_and_says_so(clone, tmp_path):
    code, out, calls = deploy(clone, tmp_path, "prod", rm_lock_fails=1)
    assert code != 0, out
    assert "The deployment lock could not be removed" in out
    assert (clone / ".git" / "portal-deploy.lock").exists()
    assert calls_of(calls, "firewall-rule delete")


def test_a_main_that_moves_during_the_run_does_not_change_what_ships(clone, tmp_path):
    pinned = head(clone)
    code, out, calls = deploy(clone, tmp_path, "prod", move_main=clone)
    assert code == 0, out
    assert head(clone) != pinned, "the stand-in az should have moved main while the script waited"
    state = tmp_path / "state"
    assert (state / "migrated-marker.txt").read_text() == "A\n"
    assert "# changed on B" not in (state / "requirements-used.txt").read_text()
    with zipfile.ZipFile(state / "uploaded.zip") as shipped:
        names = shipped.namelist()
        assert shipped.read("marker.txt") == b"A\n"
        assert b"# changed on B" not in shipped.read("requirements.txt")
    assert not [name for name in names if "__pycache__" in name or name.endswith(".pyc")]
    assert (state / f"build-{PROD_APP}").read_text() == pinned + "\n"
    assert f"Commit {pinned[:7]} is now live on prod." in out
    # The migration ran in the exported copy, not in the clone whose main moved.
    assert all(f"(in {clone})" not in line for line in calls_of(calls, "app.cli"))


def test_a_failing_rule_deletion_is_retried_and_ends_with_a_loud_last_line(clone, tmp_path):
    code, out, calls = deploy(clone, tmp_path, "prod", delete_fails=1)
    assert code != 0
    deletes = calls_of(calls, "firewall-rule delete")
    assert len(deletes) == 10, "the whole bounded window, once (the exit cleanup does not start a second one)"
    assert len(calls_of(calls, "sleep")) >= 9
    assert out.rstrip().splitlines()[-1].startswith("!!! A FIREWALL RULE MAY STILL BE OPEN on the prod database")
    assert "firewall-rule delete" in out.rstrip().splitlines()[-1]
    for word in FORBIDDEN:
        assert word not in out, word


def test_a_failed_migration_still_closes_the_rule_and_hides_hosts_and_addresses(clone, tmp_path):
    code, out, calls = deploy(clone, tmp_path, "prod", migrate_fails=1)
    assert code != 0
    assert "The migration failed" in out and "<host-hidden>" in out and "<address-hidden>" in out
    assert not (tmp_path / "state" / "rule").exists()
    assert not calls_of(calls, "webapp deploy")
    for word in FORBIDDEN:
        assert word not in out, word

    # Both at once: the exit cleanup retries, then says so last, and still prints nothing it should not.
    code, out, calls = deploy(clone, tmp_path, "prod", migrate_fails=1, delete_fails=1)
    assert code != 0
    assert len(calls_of(calls, "firewall-rule delete")) == 10
    assert out.rstrip().splitlines()[-1].startswith("!!! A FIREWALL RULE MAY STILL BE OPEN on the prod database")
    for word in FORBIDDEN:
        assert word not in out, word


def test_the_lock_is_held_while_the_firewall_cleanup_runs_after_a_failure(clone, tmp_path):
    lock = clone / ".git" / "portal-deploy.lock"
    for stub in ({"migrate_fails": 1}, {"migrate_fails": 1, "delete_fails": 1}):
        code, out, calls = deploy(clone, tmp_path, "prod", lock_dir=lock, **stub)
        assert code != 0
        deletes = [line for line in calls if line.endswith("-at-rule-delete")]
        assert deletes and set(deletes) == {"lock-held-at-rule-delete"}, deletes
        assert not lock.exists(), "released once the cleanup is over"
    # Still the loud last line when the removal fails: releasing the lock prints nothing.
    assert out.rstrip().splitlines()[-1].startswith("!!! A FIREWALL RULE MAY STILL BE OPEN")


def test_an_interrupted_create_is_found_and_removed(clone, tmp_path):
    code, out, calls = deploy(clone, tmp_path, "prod", create_interrupted=1)
    assert code != 0
    assert "Could not open the temporary firewall rule on the prod database." in out
    # The first listing was empty while Azure was still applying the rule; the cleanup kept looking and removed it.
    assert calls_of(calls, "firewall-rule delete")
    assert not (tmp_path / "state" / "rule").exists() and not (tmp_path / "state" / "rule-pending").exists()
    assert "MAY STILL BE OPEN" not in out
    for word in FORBIDDEN:
        assert word not in out, word


def test_a_site_running_another_build_fails_even_with_the_right_app_version(clone, tmp_path):
    short = head(clone)[:7]
    (tmp_path / "state").mkdir()
    # The setting says this commit, but the site ignores the upload and runs an older server-built copy.
    (tmp_path / "state" / f"version-{PROD_APP}").write_text(short + "\n")
    code, out, calls = deploy(clone, tmp_path, "prod", served_build="0123456789abcdef0123456789abcdef01234567")
    assert code != 0
    assert f"/healthz never reported version {short}" in out and "last version 0123456" in out
    assert "oryx-manifest.toml" in out and "is now live" not in out
    assert calls_of(calls, "webapp deploy")
    for word in FORBIDDEN:
        assert word not in out, word


def test_the_upload_empties_the_web_root_and_no_setting_supplies_the_version(clone, tmp_path):
    code, out, calls = deploy(clone, tmp_path, "prod")
    assert code == 0, out
    uploads = calls_of(calls, "webapp deploy")
    assert len(uploads) == 1
    words = uploads[0].split()
    assert words[words.index("--type") + 1] == "zip" and words[words.index("--clean") + 1] == "true"
    assert not [line for line in calls if "APP_VERSION" in line or "appsettings set" in line]


def test_enabled_server_build_stops_before_post_deployment_check(clone, tmp_path):
    code, out, calls = deploy(clone, tmp_path, "prod", build_on=1)
    assert code != 0
    assert "oryx-manifest.toml" in out and "ignores the uploaded files" in out
    assert not calls_of(calls, "/healthz")


def test_the_zip_holds_the_commit_its_packages_and_the_build_file_only(clone, tmp_path):
    # A file that is in the history but deleted by the pinned commit must not ship.
    git = ["git", "-C", str(clone)]
    (clone / "gone.png").write_bytes(b"old picture")
    subprocess.run([*git, "add", "gone.png"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "add"], check=True, env=git_env())
    subprocess.run([*git, "rm", "-q", "gone.png"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "remove"], check=True, env=git_env())
    pinned = head(clone)
    code, out, _ = deploy(clone, tmp_path, "prod")
    assert code == 0, out
    committed = set(subprocess.run([*git, "ls-tree", "-r", "--name-only", pinned],
                                   check=True, capture_output=True, text=True).stdout.split())
    with zipfile.ZipFile(tmp_path / "state" / "uploaded.zip") as shipped:
        files = {name for name in shipped.namelist() if not name.endswith("/")}
        assert shipped.read("build-commit.txt") == (pinned + "\n").encode()
    assert committed <= files
    extra = files - committed
    assert extra and all(name == "build-commit.txt" or name.startswith(".python_packages/") for name in extra), extra
    assert "gone.png" not in files


# ---------------------------------------------------------------------------
# --stop-app: a release whose schema change the running code cannot live with
# ---------------------------------------------------------------------------

def position(calls, words):
    found = [index for index, line in enumerate(calls) if words in line]
    assert found, f"no call with {words!r}"
    return found[0]


def test_the_default_path_never_stops_the_app(clone, tmp_path):
    code, out, calls = deploy(clone, tmp_path, "prod")
    assert code == 0, out
    assert not calls_of(calls, "webapp stop") and not calls_of(calls, "webapp start")
    assert "--restart true" in calls_of(calls, "webapp deploy")[0]
    assert "--track-status false" not in calls_of(calls, "webapp deploy")[0]


def test_stop_app_stops_before_migrating_and_starts_after_the_upload(clone, tmp_path):
    code, out, calls = deploy(clone, tmp_path, "prod", "--stop-app")
    assert code == 0, out
    sign_in = position(calls, "curl -s -o /dev/null")
    stop, migrate = position(calls, "webapp stop"), position(calls, "-m app.cli migrate")
    upload, start = position(calls, "webapp deploy"), position(calls, "webapp start")
    health_checks = [index for index, line in enumerate(calls) if "/healthz" in line]
    assert sign_in < stop < migrate < upload < start < health_checks[0], "sign-in check, stop, migrate, upload, start, post-deployment check"
    assert "--restart false" in calls[upload]
    assert "--track-status false" in calls[upload]
    assert f"Commit {head(clone)[:7]} is now live on prod." in out
    for word in FORBIDDEN:
        assert word not in out, word


def test_stop_app_dry_run_shows_the_stop_and_the_start(clone, tmp_path):
    code, out, _calls = deploy(clone, tmp_path, "prod", "--dry-run", "--stop-app")
    assert code == 0, out
    lines = out.splitlines()
    stop = next(i for i, line in enumerate(lines) if line.startswith("DRY-RUN") and "az webapp stop" in line)
    start = next(i for i, line in enumerate(lines) if line.startswith("DRY-RUN") and "az webapp start" in line)
    migrate = next(i for i, line in enumerate(lines) if "app.cli migrate" in line)
    upload = next(i for i, line in enumerate(lines) if "az webapp deploy" in line)
    assert stop < migrate < upload < start
    assert any("poll /healthz" in line for line in lines[start:]), "post-deployment verification is unchanged and comes last"


@pytest.mark.parametrize("prior_state,restart_expected", [("Running", True), ("Stopped", False)])
def test_stop_app_recovers_a_running_app_when_stop_returns_an_error(clone, tmp_path, prior_state, restart_expected):
    code, out, calls = deploy(clone, tmp_path, "prod", "--stop-app",
                              pre_stop_state=prior_state, stop_ack_lost=1)
    assert code == (27 if restart_expected else 1), out
    assert not calls_of(calls, "-m app.cli migrate")
    assert not calls_of(calls, "webapp deploy")
    assert bool(calls_of(calls, "webapp start")) is restart_expected
    assert (tmp_path / "state" / "app-stopped").exists() is not restart_expected


def test_stop_app_keeps_old_code_stopped_when_the_migration_fails(clone, tmp_path):
    code, out, calls = deploy(clone, tmp_path, "prod", "--stop-app", migrate_fails=1, partial_migration=1)
    assert code != 0
    assert (tmp_path / "state" / "earlier-migration-committed").exists()
    assert not calls_of(calls, "webapp start")
    assert (tmp_path / "state" / "app-stopped").exists()
    assert not calls_of(calls, "webapp deploy")
    assert "must remain stopped" in out
    for word in FORBIDDEN:
        assert word not in out, word


def test_stop_app_leaves_the_app_stopped_when_the_upload_fails_after_the_migration(clone, tmp_path):
    code, out, calls = deploy(clone, tmp_path, "prod", "--stop-app", deploy_fails=1)
    assert code != 0
    assert not calls_of(calls, "webapp start"), "the old code must not run against the new schema"
    assert "must remain stopped" in out


def test_recover_stopped_owner_checks_configuration_then_uploads_before_start(clone, tmp_path):
    code, out, calls = deploy(clone, tmp_path, "prod", "--recover-stopped",
                              pre_stop_state="Stopped", owner_response="owner")
    assert code == 0, out
    assert position(calls, "configreferences/appsettings/PORTAL_OWNER_AUTH") < position(calls, "webapp deploy")
    assert position(calls, "-m app.cli migrate") < position(calls, "webapp deploy") < position(calls, "webapp start")
    assert position(calls, "webapp start") < position(calls, "curl -s -o /dev/null")
    for word in FORBIDDEN:
        assert word not in out


def test_recover_stopped_refuses_bad_owner_configuration(clone, tmp_path):
    code, out, calls = deploy(clone, tmp_path, "prod", "--recover-stopped",
                              pre_stop_state="Stopped", owner_response="owner", owner_bad_config=1)
    assert code != 0, out
    assert not calls_of(calls, "webapp deploy") and not calls_of(calls, "webapp start")


def test_recover_stopped_stops_again_after_bad_running_code(clone, tmp_path):
    code, out, calls = deploy(clone, tmp_path, "prod", "--recover-stopped",
                              pre_stop_state="Stopped", owner_response="owner", served_build="0123456")
    assert code != 0, out
    assert position(calls, "webapp start") < position(calls, "webapp stop")
    assert (tmp_path / "state" / "app-stopped").exists()


def test_recover_stopped_stops_again_after_bad_sign_in(clone, tmp_path):
    code, out, calls = deploy(clone, tmp_path, "prod", "--recover-stopped",
                              pre_stop_state="Stopped", owner_response="generic-401")
    assert code != 0, out
    assert position(calls, "webapp start") < position(calls, "webapp stop")
    assert (tmp_path / "state" / "app-stopped").exists()


@pytest.mark.parametrize("bad_setting", [{"bad_reference": 1}, {"reference_status": "Failed"}])
def test_recover_stopped_refuses_unresolved_or_wrong_owner_secret(clone, tmp_path, bad_setting):
    code, out, calls = deploy(clone, tmp_path, "prod", "--recover-stopped",
                              pre_stop_state="Stopped", owner_response="owner", **bad_setting)
    assert code != 0, out
    assert not calls_of(calls, "webapp deploy") and not calls_of(calls, "webapp start")


def test_recover_stopped_dry_run_succeeds(clone, tmp_path):
    code, out, _ = deploy(clone, tmp_path, "prod", "--dry-run", "--recover-stopped")
    assert code == 0, out


def test_failed_migration_with_unchanged_ledger_restarts_running_code(clone, tmp_path):
    code, out, calls = deploy(clone, tmp_path, "prod", "--stop-app", migrate_fails=1)
    assert code != 0 and "The migration failed" in out
    assert calls_of(calls, "webapp start") and "ledger proved unchanged" in out
    assert not calls_of(calls, "webapp deploy")
    assert not (tmp_path / "state" / "app-stopped").exists()
    for word in FORBIDDEN:
        assert word not in out


@pytest.mark.parametrize("phase", ["before", "after"])
def test_failed_migration_with_unreadable_ledger_stays_stopped(clone, tmp_path, phase):
    code, out, calls = deploy(clone, tmp_path, "prod", "--stop-app", migrate_fails=1, ledger_fail=phase)
    assert code != 0 and "The migration failed" in out
    assert not calls_of(calls, "webapp start")
    assert (tmp_path / "state" / "app-stopped").exists()
    for word in FORBIDDEN:
        assert word not in out


def test_failed_recovery_never_restarts_previously_stopped_code(clone, tmp_path):
    code, out, calls = deploy(clone, tmp_path, "prod", "--recover-stopped", pre_stop_state="Stopped",
                              owner_response="owner", migrate_fails=1)
    assert code != 0 and "The migration failed" in out
    assert not calls_of(calls, "webapp start")
    assert (tmp_path / "state" / "app-stopped").exists()


@pytest.mark.parametrize("options", [("--stop-app", "--recover-stopped"), ("--recover-stopped", "--stop-app")])
def test_stop_and_recovery_options_are_mutually_exclusive(clone, tmp_path, options):
    code, out, calls = deploy(clone, tmp_path, "prod", *options)
    assert code != 0 and "Use either --stop-app or --recover-stopped" in out
    assert not calls_of(calls, "webapp")


def test_failed_recovery_before_start_does_not_stop_again(clone, tmp_path):
    code, out, calls = deploy(clone, tmp_path, "prod", "--recover-stopped", pre_stop_state="Stopped",
                              owner_response="owner", migrate_fails=1)
    assert code != 0, out
    assert not calls_of(calls, "webapp start") and not calls_of(calls, "webapp stop")
    assert (tmp_path / "state" / "app-stopped").exists()
