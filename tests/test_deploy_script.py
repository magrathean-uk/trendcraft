# What it is for: runs infra/deploy.sh for real against stand-in az, curl, python and sleep commands in a throwaway clone, to prove the gate to prod, the pinned commit, the firewall cleanup and the hiding of names and addresses.
# What uses it: pytest, through check.sh (no cloud resource and no network is touched).
# What would break without it: prod could start after test failed its smoke check, a moving main could ship other files than the commit reported, or a failed cleanup could leave a firewall rule open unnoticed.

import os
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PREFIX = "demo"
TEST_APP = f"{PREFIX}-test"

pytestmark = pytest.mark.skipif(
    any(shutil.which(tool) is None for tool in ("bash", "git", "jq", "zip", "tar")),
    reason="needs bash, git, jq, zip and tar",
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
    echo "postgresql://portal_owner:s3cret-pass@demo-test-pg.postgres.database.azure.com:5432/portal?sslmode=require"
    exit 0 ;;
  "postgres flexible-server firewall-rule create"*)
    if [ -n "${STUB_CREATE_INTERRUPTED:-}" ]; then
      # Azure accepted it, but the command failed before saying so; the rule shows up on a later listing.
      echo 0 >"$state/rule-pending"
      echo "ERROR: timed out talking to demo-test-pg in demo-rg for 203.0.113.7" >&2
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
    if [ -n "${STUB_DELETE_FAILS:-}" ]; then
      echo "ERROR: (ServerBusy) demo-test-pg in resource group demo-rg (demo-test-pg.postgres.database.azure.com, 203.0.113.7) is busy" >&2
      exit 1
    fi
    rm -f "$state/rule"; exit 0 ;;
  "webapp deploy"*) cp "$(value_of --src-path "$@")" "$state/uploaded.zip"; exit 0 ;;
  "webapp config appsettings set"*)
    v="$(value_of --settings "$@")"; echo "${v#APP_VERSION=}" >"$state/version-$(value_of --name "$@")"; exit 0 ;;
  "rest"*) printf 'True\tTrue\tRedirectToLoginPage\n'; exit 0 ;;
esac
exit 0
"""

CURL = r"""#!/bin/bash
state="$STUB_STATE"
echo "curl $*" >>"$state/calls.log"
out="" url=""
while [ $# -gt 0 ]; do
  case "$1" in -o) out="$2"; shift ;; https://*) url="$1" ;; esac
  shift
done
host="${url#https://}"; host="${host%%/*}"; app="${host%.azurewebsites.net}"
case "$url" in
  https://api.ipify.org*) echo 203.0.113.7 ;;
  */healthz)
    version="$(cat "$state/version-$app" 2>/dev/null || echo old1234)"
    printf '{"status":"ok","sync_age_s":%s,"version":"%s"}' "${STUB_SYNC_AGE:-12}" "$version" >"$out"
    printf 200 ;;
  */)
    if [ "$app" = "$STUB_NO_REDIRECT_APP" ]; then printf '200 \n'
    else printf '302 https://%s/.auth/login/aad?post_login_redirect_uri=%%2F\n' "$host"; fi ;;
esac
exit 0
"""

# The project's Python: answers the import and connection probes, records which files it migrated from.
PYTHON = r"""#!/bin/bash
state="$STUB_STATE"
echo "python $* (in $PWD)" >>"$state/calls.log"
[ "$1" = -c ] && exit 0
if [ "$1 $2" = "-m app.cli" ]; then
  cp marker.txt "$state/migrated-marker.txt"
  if [ -n "${STUB_MIGRATE_FAILS:-}" ]; then
    echo 'psycopg.OperationalError: connection to server at "demo-test-pg.postgres.database.azure.com" (203.0.113.9), port 5432 failed (postgresql://portal_owner:s3cret-pass@demo-test-pg.postgres.database.azure.com/portal)' >&2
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


def deploy(clone, tmp_path, environment, **stub):
    """Runs clone/infra/deploy.sh <environment> for real against the stand-ins. Returns (exit code, output, calls)."""
    bin_dir, state = tmp_path / "bin", tmp_path / "state"
    for folder in (bin_dir, state):
        folder.mkdir(exist_ok=True)
    for name, body in {"az": AZ, "curl": CURL, "python": PYTHON, "python3": PYTHON3, "sleep": SLEEP}.items():
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    (state / "calls.log").write_text("")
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
        ["bash", str(clone / "infra" / "deploy.sh"), environment],
        cwd=clone, env=env, capture_output=False, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=120,
    )
    return done.returncode, done.stdout, (state / "calls.log").read_text().splitlines()


def calls_of(calls, words):
    return [line for line in calls if words in line]


def test_deploy_says_check_sh_must_have_passed_first(clone, tmp_path):
    code, out, _ = deploy(clone, tmp_path, "test")
    assert code == 0, out
    assert out.splitlines()[0] == "Deploy to test: ./check.sh must have passed on this commit. This script does not run it."


def test_prod_runs_only_after_test_passes_the_full_smoke_check(clone, tmp_path):
    short = head(clone)[:7]
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / f"version-{TEST_APP}").write_text(short + "\n")

    # Control: with test healthy on this commit and redirecting to sign-in, prod deploys.
    code, out, calls = deploy(clone, tmp_path, "prod")
    assert code == 0, out
    assert calls_of(calls, "webapp deploy") and "test passes the smoke check" in out

    # /healthz reports this commit, but / no longer redirects: prod must not start.
    code, out, calls = deploy(clone, tmp_path, "prod", no_redirect_app=TEST_APP)
    assert code != 0
    assert "test does not pass the smoke check" in out and "did not redirect" in out
    assert not calls_of(calls, "firewall-rule") and not calls_of(calls, "keyvault") and not calls_of(calls, "webapp")
    assert not calls_of(calls, "app.cli")

    # The same commit, but sync_age_s is not a number: also refused.
    code, out, calls = deploy(clone, tmp_path, "prod", sync_age="null")
    assert code != 0 and "numeric sync_age_s" in out
    assert not calls_of(calls, "firewall-rule")


def test_a_main_that_moves_during_the_run_does_not_change_what_ships(clone, tmp_path):
    pinned = head(clone)
    code, out, calls = deploy(clone, tmp_path, "test", move_main=clone)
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
    assert (state / f"version-{TEST_APP}").read_text().strip() == pinned[:7]
    assert f"Commit {pinned[:7]} is now live on test." in out
    # The migration ran in the exported copy, not in the clone whose main moved.
    assert all(f"(in {clone})" not in line for line in calls_of(calls, "app.cli"))


def test_a_failing_rule_deletion_is_retried_and_ends_with_a_loud_last_line(clone, tmp_path):
    code, out, calls = deploy(clone, tmp_path, "test", delete_fails=1)
    assert code != 0
    deletes = calls_of(calls, "firewall-rule delete")
    assert len(deletes) == 10, "the whole bounded window, once (the exit cleanup does not start a second one)"
    assert len(calls_of(calls, "sleep")) >= 9
    assert out.rstrip().splitlines()[-1].startswith("!!! A FIREWALL RULE MAY STILL BE OPEN on the test database")
    assert "firewall-rule delete" in out.rstrip().splitlines()[-1]
    for word in FORBIDDEN:
        assert word not in out, word


def test_a_failed_migration_still_closes_the_rule_and_hides_hosts_and_addresses(clone, tmp_path):
    code, out, calls = deploy(clone, tmp_path, "test", migrate_fails=1)
    assert code != 0
    assert "The migration failed" in out and "<host-hidden>" in out and "<address-hidden>" in out
    assert not (tmp_path / "state" / "rule").exists()
    assert not calls_of(calls, "webapp deploy")
    for word in FORBIDDEN:
        assert word not in out, word

    # Both at once: the exit cleanup retries, then says so last, and still prints nothing it should not.
    code, out, calls = deploy(clone, tmp_path, "test", migrate_fails=1, delete_fails=1)
    assert code != 0
    assert len(calls_of(calls, "firewall-rule delete")) == 10
    assert out.rstrip().splitlines()[-1].startswith("!!! A FIREWALL RULE MAY STILL BE OPEN on the test database")
    for word in FORBIDDEN:
        assert word not in out, word


def test_an_interrupted_create_is_found_and_removed(clone, tmp_path):
    code, out, calls = deploy(clone, tmp_path, "test", create_interrupted=1)
    assert code != 0
    assert "Could not open the temporary firewall rule on the test database." in out
    # The first listing was empty while Azure was still applying the rule; the cleanup kept looking and removed it.
    assert calls_of(calls, "firewall-rule delete")
    assert not (tmp_path / "state" / "rule").exists() and not (tmp_path / "state" / "rule-pending").exists()
    assert "MAY STILL BE OPEN" not in out
    for word in FORBIDDEN:
        assert word not in out, word
