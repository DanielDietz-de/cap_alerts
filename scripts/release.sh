#!/usr/bin/env bash
# Fork release staging: the version is reviewed in the ordinary feature PR.
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ $# -ne 1 ]]; then
  echo "Usage: scripts/release.sh YYYY.M.PATCH"
  echo "Update the manifest, Core reference pin if changing train, and CHANGELOG first."
  exit 2
fi
PYTHON=python3
if [[ -x .venv/bin/python ]]; then PYTHON=.venv/bin/python; fi
"$PYTHON" scripts/check_release_version.py --expected "$1"
echo "Version $1 validated. Run scripts/verify.sh and the reference Core smoke test."
echo "After reviewed merge and successful main CI: dispatch Release with version $1."
