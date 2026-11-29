#!/usr/bin/env bash
# Makes the zip that is uploaded to a web app: the committed files, the Python packages from requirements.txt built here for Linux, and build-commit.txt naming the commit.
# Run by infra/deploy.sh on the files it exported from the pinned commit, so what ships is exactly that commit; usable alone on HEAD. Usage: [BUILD_COMMIT_SHA=<full sha>] build-zip.sh <output.zip> [<exported folder>]
# Without it the web app would have to download and build the packages itself, which takes about four minutes and made the upload time out.
set -euo pipefail

# With a folder (the files of one commit, exported by git archive) the zip holds exactly that folder and its
# requirements.txt; without one it holds the committed files at HEAD of this clone. Either way it adds the packages
# and build-commit.txt, nothing else.
if [ "$#" -lt 1 ] || [ "$#" -gt 2 ]; then
  echo "Usage: build-zip.sh <output.zip> [<exported folder>]" >&2
  exit 2
fi
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
OUTPUT="$1"
case "$OUTPUT" in /*) ;; *) OUTPUT="$PWD/$OUTPUT" ;; esac
SOURCE=""
COMMIT_FILE="build-commit.txt"
if [ "$#" -eq 2 ]; then
  [ -f "$2/requirements.txt" ] || { echo "$2 is not an exported copy of the repository (no requirements.txt); nothing was zipped." >&2; exit 1; }
  SOURCE="$(cd "$2" && pwd)"
  # The exported folder has no .git, so the caller (deploy.sh) names the commit it exported.
  SHA="${BUILD_COMMIT_SHA:-}"
  [[ "$SHA" =~ ^[0-9a-f]{40}([0-9a-f]{24})?$ ]] || { echo "Set BUILD_COMMIT_SHA to the full commit the folder was exported from; nothing was zipped." >&2; exit 1; }
  [ ! -e "$SOURCE/$COMMIT_FILE" ] || { echo "$2 already holds $COMMIT_FILE, which no commit should; nothing was zipped." >&2; exit 1; }
else
  SHA="$(git -C "$ROOT" rev-parse --verify 'HEAD^{commit}')"
fi
REQUIREMENTS="${SOURCE:-$ROOT}/requirements.txt"

# Where the packages sit inside the zip. infra/lib.sh (PYTHONPATH_FOR_APP) points the web app at the same place.
PACKAGES_IN_ZIP=".python_packages/lib/site-packages"

STAGING="$(mktemp -d)"
trap 'rm -rf "$STAGING"' EXIT

rm -f "$OUTPUT"
if [ -n "$SOURCE" ]; then
  echo "Packing the exported files"
  (cd "$SOURCE" && zip -q -r -X "$OUTPUT" . -x '*/__pycache__/*' '*.pyc')
else
  echo "Packing the committed files"
  git -C "$ROOT" archive --format=zip --output "$OUTPUT" HEAD
fi

# The platform flags make the result the same whether this runs on a Mac or on Linux:
# wheels for 64-bit Linux and Python 3.13 only, never a package that must be compiled on the server.
echo "Installing requirements.txt for Linux, Python 3.13"
mkdir -p "$STAGING/$PACKAGES_IN_ZIP"
python3 -m pip install --quiet --disable-pip-version-check --no-compile \
  --only-binary=:all: --implementation cp --python-version 3.13 --abi cp313 \
  --platform manylinux2014_x86_64 --platform manylinux_2_17_x86_64 --platform manylinux_2_28_x86_64 \
  --target "$STAGING/$PACKAGES_IN_ZIP" -r "$REQUIREMENTS"

# Stop here, before uploading anything, if the two packages the start command needs are not in the folder.
for needed in gunicorn uvicorn_worker uvicorn fastapi psycopg; do
  [ -d "$STAGING/$PACKAGES_IN_ZIP/$needed" ] || { echo "The package folder has no $needed; nothing was zipped." >&2; exit 1; }
done

# The running app reads this file once at start and reports it at /healthz (app/web/routes/health.py, BUILD_COMMIT), so the
# deployment's post-deployment check proves which code runs. It exists only in the zip; git ignores it.
printf '%s\n' "$SHA" >"$STAGING/$COMMIT_FILE"
echo "Adding the packages and $COMMIT_FILE (commit ${SHA:0:7}) to the zip"
(cd "$STAGING" && zip -q -r "$OUTPUT" .python_packages "$COMMIT_FILE")
echo "Zip ready: $(du -h "$OUTPUT" | cut -f1)"
