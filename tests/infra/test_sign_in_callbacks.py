# What it is for: checks the Entra redirect addresses produced by app-registration.sh using a stand-in Azure CLI.
# What uses it: pytest through the infra checks, without connecting to Azure.
# What would break without it: re-running sign-in setup could remove a custom hostname's callback.

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
pytestmark = pytest.mark.skipif(
    any(shutil.which(tool) is None for tool in ("bash", "jq")),
    reason="needs bash and jq",
)

AZ = r"""#!/bin/bash
echo "$*" >>"$STUB_STATE"
case "$*" in
  "account show"*) exit 0 ;;
  "account get-access-token"*) echo test-token ;;
  "webapp show"*) echo '["portal.azurewebsites.net","demo.example.invalid","portal.scm.azurewebsites.net"]' ;;
  "ad sp show"*)
    case "$*" in
      *openid*) echo 37f7f235-527c-4136-accd-4a02d197296e ;;
      *profile*) echo 14dad69e-099b-42c9-810b-d002981feec1 ;;
      *email*) echo 64a6cdd6-aab1-4aaf-94b8-3cc8405e90d0 ;;
      *User.Read*) echo e1fe6dd8-ba31-4d61-89e7-88639da4683d ;;
    esac ;;
  "ad app list"*) echo 11111111-1111-4111-8111-111111111111 ;;
  "ad app show"*)
    case "$*" in
      *redirectUris*) printf '%s\n' "${STUB_EXISTING_URIS:-[]}" ;;
      *requiredResourceAccess*) printf '%s\n' 37f7f235-527c-4136-accd-4a02d197296e 14dad69e-099b-42c9-810b-d002981feec1 64a6cdd6-aab1-4aaf-94b8-3cc8405e90d0 e1fe6dd8-ba31-4d61-89e7-88639da4683d ;;
      *contains*) echo true ;;
      *) echo 22222222-2222-4222-8222-222222222222 ;;
    esac ;;
  "ad sp list"*) echo 33333333-3333-4333-8333-333333333333 ;;
  "webapp config appsettings list"*) echo MICROSOFT_PROVIDER_AUTHENTICATION_SECRET ;;
esac
exit 0
"""


def run_registration(tmp_path, *options, existing="[]"):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "az").write_text(AZ)
    (bin_dir / "curl").write_text("#!/bin/bash\nprintf 204\n")
    for command in bin_dir.iterdir():
        command.chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "STUB_STATE": str(tmp_path / "calls"),
        "STUB_EXISTING_URIS": existing,
        "TMPDIR": str(tmp_path),
    }
    return subprocess.run(
        ["bash", str(ROOT / "infra/app-registration.sh"), *options, "--webapp-rg", "demo-rg",
         "--webapp", "portal", "TrendCraft", "portal.azurewebsites.net"],
        env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=30,
    )


def register(tmp_path, *options, existing="[]"):
    """Runs the registration script and returns the az ad app update line it made, which holds the callbacks."""
    result = run_registration(tmp_path, *options, existing=existing)
    assert result.returncode == 0, result.stdout
    return next(line for line in (tmp_path / "calls").read_text().splitlines() if line.startswith("ad app update "))


def test_rerun_preserves_callbacks_for_currently_bound_hostnames(tmp_path):
    update = register(tmp_path)
    assert "https://portal.azurewebsites.net/.auth/login/aad/callback" in update
    assert "https://demo.example.invalid/.auth/login/aad/callback" in update
    assert "portal.scm.azurewebsites.net" not in update


def test_rerun_keeps_the_custom_domain_callback_even_when_it_is_not_listed_as_bound(tmp_path):
    update = register(tmp_path, "--extra-host", "trendcraft.hu", "--extra-host", "demo.example.invalid")
    assert "https://trendcraft.hu/.auth/login/aad/callback" in update
    assert update.count("https://demo.example.invalid/.auth/login/aad/callback") == 1, "no callback twice"
    assert update.index("https://portal.azurewebsites.net/") < update.index("https://trendcraft.hu/"), "the app's own address stays first"


def test_an_extra_host_that_is_not_a_host_name_is_refused(tmp_path):
    result = run_registration(tmp_path, "--extra-host", "evil.example/x")
    assert result.returncode != 0 and "extra host name looks wrong" in result.stdout


def test_rerun_keeps_a_callback_already_on_the_registration_that_the_script_does_not_ask_for(tmp_path):
    existing = '["https://trendcraft.hu/.auth/login/aad/callback","https://old.example.invalid/.auth/login/aad/callback","https://portal.azurewebsites.net/.auth/login/aad/callback"]'
    update = register(tmp_path, existing=existing)
    assert "https://trendcraft.hu/.auth/login/aad/callback" in update
    assert "https://old.example.invalid/.auth/login/aad/callback" in update
    assert update.count("https://portal.azurewebsites.net/.auth/login/aad/callback") == 1, "no callback twice"
    assert update.index("https://portal.azurewebsites.net/") < update.index("https://old.example.invalid/"), "the app's own address stays first"


def test_a_callback_already_on_the_registration_is_not_added_twice_even_when_it_is_the_last_one_requested(tmp_path):
    last = "https://demo.example.invalid/.auth/login/aad/callback"
    update = register(tmp_path, "--extra-host", "trendcraft.hu", existing=f'["{last}"]')
    assert update.count(last) == 1
    (tmp_path / "again").mkdir()
    update = register(tmp_path / "again", "--extra-host", "trendcraft.hu", existing=f'["{last}","{last}","https://old.example.invalid/.auth/login/aad/callback"]')
    assert update.count(last) == 1 and update.count("https://old.example.invalid/.auth/login/aad/callback") == 1


def test_a_callback_is_removed_only_when_pruning_is_asked_for(tmp_path):
    existing = '["https://trendcraft.hu/.auth/login/aad/callback","https://old.example.invalid/.auth/login/aad/callback"]'
    update = register(tmp_path, "--prune-callbacks", existing=existing)
    assert "https://old.example.invalid/" not in update and "https://trendcraft.hu/" not in update
    assert "https://portal.azurewebsites.net/.auth/login/aad/callback" in update


def test_unreadable_callbacks_stop_the_update_before_anything_is_written(tmp_path):
    result = run_registration(tmp_path, existing="not json")
    assert result.returncode != 0 and "could not be read" in result.stdout
    assert "ad app update" not in (tmp_path / "calls").read_text()
