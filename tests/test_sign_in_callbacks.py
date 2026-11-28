# What it is for: checks the Entra redirect addresses produced by app-registration.sh using a stand-in Azure CLI.
# What uses it: pytest through the infra checks, without connecting to Azure.
# What would break without it: re-running sign-in setup could remove a custom hostname's callback.

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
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
      *requiredResourceAccess*) printf '%s\n' 37f7f235-527c-4136-accd-4a02d197296e 14dad69e-099b-42c9-810b-d002981feec1 64a6cdd6-aab1-4aaf-94b8-3cc8405e90d0 e1fe6dd8-ba31-4d61-89e7-88639da4683d ;;
      *contains*) echo true ;;
      *) echo 22222222-2222-4222-8222-222222222222 ;;
    esac ;;
  "ad sp list"*) echo 33333333-3333-4333-8333-333333333333 ;;
  "webapp config appsettings list"*) echo MICROSOFT_PROVIDER_AUTHENTICATION_SECRET ;;
esac
exit 0
"""


def test_rerun_preserves_callbacks_for_currently_bound_hostnames(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "az").write_text(AZ)
    (bin_dir / "curl").write_text("#!/bin/bash\nprintf 204\n")
    for command in bin_dir.iterdir():
        command.chmod(0o755)
    state = tmp_path / "calls"
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "STUB_STATE": str(state),
        "TMPDIR": str(tmp_path),
    }
    result = subprocess.run(
        ["bash", str(ROOT / "infra/app-registration.sh"), "--webapp-rg", "demo-rg",
         "--webapp", "portal", "Client Portal", "portal.azurewebsites.net"],
        env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=30,
    )
    assert result.returncode == 0, result.stdout
    update = next(line for line in state.read_text().splitlines() if line.startswith("ad app update "))
    assert "https://portal.azurewebsites.net/.auth/login/aad/callback" in update
    assert "https://demo.example.invalid/.auth/login/aad/callback" in update
    assert "portal.scm.azurewebsites.net" not in update
