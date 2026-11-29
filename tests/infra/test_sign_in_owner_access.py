# What it is for: checks the opt-in owner access settings and Key Vault preconditions through sign-in.sh.
# What uses it: pytest with a stand-in Azure CLI, without cloud changes.
# What would break without it: sign-in could be made optional before its owner credentials are ready.

import json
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
echo "$*" >>"$STUB_STATE/calls"
case "$*" in
  "account show"*) exit 0 ;;
  "webapp show"*) echo portal.azurewebsites.net ;;
  "webapp identity show"*) echo 11111111-1111-4111-8111-111111111111 ;;
  "keyvault show"*) echo /subscriptions/mock/resourceGroups/demo-rg/providers/Microsoft.KeyVault/vaults/demo-kv ;;
  "ad app list"*) echo 22222222-2222-4222-8222-222222222222 ;;
  "webapp config appsettings list"*) printf '%s\n' "${STUB_OWNER_REF:-}" ;;
  "rest"*)
    case "$*" in
      *configreferences/appsettings/PORTAL_OWNER_AUTH*) echo "${STUB_OWNER_STATUS:-}" ;;
      *configreferences/appsettings/MICROSOFT_PROVIDER_AUTHENTICATION_SECRET*) echo Resolved ;;
      *"--method put"*)
        while [ "$#" -gt 0 ]; do
          if [ "$1" = "--body" ]; then cp "${2#@}" "$STUB_STATE/auth.json"; break; fi
          shift
        done ;;
    esac ;;
esac
exit 0
"""


@pytest.fixture
def setup(tmp_path):
    infra = tmp_path / "infra"
    infra.mkdir()
    for name in ("sign-in.sh", "lib.sh", "authsettings.json"):
        shutil.copy2(ROOT / "infra" / name, infra / name)
    registration = infra / "app-registration.sh"
    registration.write_text("#!/bin/bash\necho \"registration $*\" >>\"$STUB_STATE/calls\"\n")
    registration.chmod(0o755)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "az").write_text(AZ)
    (bin_dir / "az").chmod(0o755)
    state = tmp_path / "state"
    state.mkdir()
    (state / "calls").write_text("")
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "TMPDIR": str(tmp_path), "STUB_STATE": str(state)}
    return infra, state, env


def sign_in(setup, *args, owner_ref="", owner_status=""):
    infra, state, env = setup
    result = subprocess.run(
        ["bash", str(infra / "sign-in.sh"), *args, "demo"],
        env={**env, "STUB_OWNER_REF": owner_ref, "STUB_OWNER_STATUS": owner_status},
        text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=30,
    )
    return result, state


def test_owner_access_requires_the_correct_resolved_key_vault_reference(setup):
    ref = "@Microsoft.KeyVault(VaultName=demo-kv;SecretName=prod-owner-auth)"
    result, state = sign_in(setup, "--owner-access", owner_ref=ref, owner_status="Resolved")
    assert result.returncode == 0, result.stdout
    config = json.loads((state / "auth.json").read_text())["properties"]
    assert config["platform"]["enabled"] is True
    assert config["globalValidation"]["requireAuthentication"] is False
    assert config["globalValidation"]["unauthenticatedClientAction"] == "AllowAnonymous"
    excluded_paths = json.loads((ROOT / "infra" / "authsettings.json").read_text())["properties"]["globalValidation"]["excludedPaths"]
    assert config["globalValidation"]["excludedPaths"] == [path for path in excluded_paths if path != "/"]
    assert config["identityProviders"]["azureActiveDirectory"]["enabled"] is True


@pytest.mark.parametrize("ref,status", [
    ("", "Resolved"),
    ("@Microsoft.KeyVault(VaultName=other;SecretName=prod-owner-auth)", "Resolved"),
    ("@Microsoft.KeyVault(VaultName=demo-kv;SecretName=prod-owner-auth)", "AccessToKeyVaultDenied"),
])
def test_owner_access_fails_before_mutation_when_reference_is_unready(setup, ref, status):
    result, state = sign_in(setup, "--owner-access", owner_ref=ref, owner_status=status)
    assert result.returncode != 0
    assert not (state / "auth.json").exists()
    assert "registration" not in (state / "calls").read_text()


def test_normal_mode_keeps_authentication_required(setup):
    result, state = sign_in(setup)
    assert result.returncode == 0, result.stdout
    auth = json.loads((state / "auth.json").read_text())["properties"]["globalValidation"]
    assert auth["requireAuthentication"] is True
    assert auth["unauthenticatedClientAction"] == "RedirectToLoginPage"
    assert auth["excludedPaths"] == json.loads((ROOT / "infra" / "authsettings.json").read_text())["properties"]["globalValidation"]["excludedPaths"]
    assert "/" in auth["excludedPaths"]


def test_the_registration_is_named_trendcraft_and_keeps_the_custom_domain_callback(setup):
    result, state = sign_in(setup)
    assert result.returncode == 0, result.stdout
    registration = next(line for line in (state / "calls").read_text().splitlines() if line.startswith("registration "))
    assert registration.endswith(" TrendCraft portal.azurewebsites.net")
    assert "--extra-host trendcraft.hu" in registration, "a re-run must not drop the custom domain's callback"
    assert "Client Portal" not in registration


def test_a_custom_domain_override_never_drops_the_trendcraft_callback(setup):
    infra, state, env = setup
    result = subprocess.run(
        ["bash", str(infra / "sign-in.sh"), "demo"],
        env={**env, "PORTAL_CUSTOM_DOMAIN": "other.example.invalid", "STUB_OWNER_REF": "", "STUB_OWNER_STATUS": ""},
        text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=30,
    )
    assert result.returncode == 0, result.stdout
    registration = next(line for line in (state / "calls").read_text().splitlines() if line.startswith("registration "))
    assert "--extra-host trendcraft.hu" in registration and "--extra-host other.example.invalid" in registration
    assert "--prune-callbacks" not in registration
