#!/usr/bin/env bash
# Makes the zip that is uploaded to a web app: the committed files plus the Python packages from requirements.txt, built here for Linux.
# Run by .github/workflows/deploy.yml (test and prod) and by infra/experiment.sh, so every deploy ships the same thing. Usage: build-zip.sh <output.zip>
# Without it the web app would have to download and build the packages itself, which takes about four minutes and made the upload time out.
set -euo pipefail

if [ "$#" -ne 1 ]; then
  echo "Usage: build-zip.sh <output.zip>" >&2
  exit 2
fi
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
OUTPUT="$1"
case "$OUTPUT" in /*) ;; *) OUTPUT="$PWD/$OUTPUT" ;; esac

# Where the packages sit inside the zip. infra/lib.sh (PYTHONPATH_FOR_APP) points the web app at the same place.
PACKAGES_IN_ZIP=".python_packages/lib/site-packages"

STAGING="$(mktemp -d)"
trap 'rm -rf "$STAGING"' EXIT

echo "Packing the committed files"
rm -f "$OUTPUT"
git -C "$ROOT" archive --format=zip --output "$OUTPUT" HEAD

# The platform flags make the result the same whether this runs on the Linux runner or on a Mac:
# wheels for 64-bit Linux and Python 3.13 only, never a package that must be compiled on the server.
echo "Installing requirements.txt for Linux, Python 3.13"
mkdir -p "$STAGING/$PACKAGES_IN_ZIP"
python3 -m pip install --quiet --disable-pip-version-check --no-compile \
  --only-binary=:all: --implementation cp --python-version 3.13 --abi cp313 \
  --platform manylinux2014_x86_64 --platform manylinux_2_17_x86_64 --platform manylinux_2_28_x86_64 \
  --target "$STAGING/$PACKAGES_IN_ZIP" -r "$ROOT/requirements.txt"

# Stop here, before uploading anything, if the two packages the start command needs are not in the folder.
for needed in gunicorn uvicorn_worker uvicorn fastapi psycopg; do
  [ -d "$STAGING/$PACKAGES_IN_ZIP/$needed" ] || { echo "The package folder has no $needed; nothing was zipped." >&2; exit 1; }
done

echo "Adding the packages to the zip"
(cd "$STAGING" && zip -q -r "$OUTPUT" .python_packages)
echo "Zip ready: $(du -h "$OUTPUT" | cut -f1)"
