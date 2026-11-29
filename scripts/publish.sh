#!/usr/bin/env bash
# Publish only a reviewed, CI-verified main version. No branch-hash installs.
set -euo pipefail
cd "$(dirname "$0")/.."
REPO="DanielDietz-de/cap_alerts"
[[ $# -ge 1 ]] || { echo "Usage: $0 VERSION [--zone-data FILE]"; exit 2; }
VERSION=$1
shift
ZONE_DATA=""
if [[ $# -gt 0 ]]; then
  [[ $# -eq 2 && $1 == --zone-data && -f $2 ]] || exit 2
  ZONE_DATA=$(realpath "$2")
fi

PYTHON=python3
if [[ -x .venv/bin/python ]]; then PYTHON=.venv/bin/python; fi
"$PYTHON" scripts/check_release_version.py --expected "$VERSION"
TAG="v$VERSION"
[[ $(git branch --show-current) == main ]] || {
  echo "Publish from main only"; exit 1;
}
[[ -z $(git status --porcelain --untracked-files=no) ]] || {
  echo "Tracked working tree must be clean"; exit 1;
}
git fetch origin main --tags
SHA=$(git rev-parse HEAD)
[[ "$SHA" == "$(git rev-parse origin/main)" ]] || {
  echo "Main changed or is not synchronized"; exit 1;
}

# Require a successful CI run for precisely the current main tree, not a
# prior version or another branch. No release on a failed or missing gate.
CI=$(gh api -X GET "repos/$REPO/actions/workflows/ci.yml/runs" \
  -f head_sha="$SHA" -f branch=main -f per_page=100 \
  --jq '[.workflow_runs[] | select(.event == "push" or .event == "workflow_dispatch")] | sort_by(.created_at) | last | .conclusion // ""')
[[ "$CI" == success ]] || { echo "Main CI is not green for this release"; exit 1; }

# An already-published release or a tag pointing anywhere else is immutable.
if gh release view "$TAG" --repo "$REPO" >/dev/null 2>&1; then
  echo "Release $TAG already exists; refusing to overwrite"; exit 1
fi
if git rev-parse -q --verify "$TAG^{commit}" >/dev/null; then
  [[ $(git rev-parse "$TAG^{commit}") == "$SHA" ]] || {
    echo "Tag $TAG points to a different commit"; exit 1;
  }
fi

ASSET_DIR=$(mktemp -d)
trap 'rm -rf "$ASSET_DIR"' EXIT
ASSET="$ASSET_DIR/cap_alerts.zip"
git archive --format=zip -o "$ASSET" "$SHA:custom_components/cap_alerts"
"$PYTHON" - "$ASSET" "$VERSION" <<'PY'
import json
import sys
import zipfile

with zipfile.ZipFile(sys.argv[1]) as archive:
    assert archive.testzip() is None
    manifest = json.loads(archive.read("manifest.json"))
    assert manifest["version"] == sys.argv[2]
    assert manifest["domain"] == "cap_alerts"
    assert "providers/dwd.py" in archive.namelist()
PY
ASSETS=("$ASSET")
# Retain support for the upstream's optional NWS zone dataset.
if [[ -n "$ZONE_DATA" ]]; then
  ZONE_SHA=$(sha256sum "$ZONE_DATA" | cut -d' ' -f1)
  git show "$SHA:custom_components/cap_alerts/providers/nws_zone_data.py" |
    grep -Fq "\"$ZONE_SHA\"" || { echo "Unrecognized NWS zone dataset"; exit 1; }
  cp "$ZONE_DATA" "$ASSET_DIR/cap_alerts.nws_zones.jsonl.gz"
  ASSETS+=("$ASSET_DIR/cap_alerts.nws_zones.jsonl.gz")
fi

"$PYTHON" - "$VERSION" "$ASSET_DIR/notes.md" <<'PY'
from pathlib import Path
import re
import sys

text = Path("CHANGELOG.md").read_text()
match = re.search(
    rf"^## {re.escape(sys.argv[1])}(?: |$).*?\n(.*?)(?=^## |\Z)",
    text, re.MULTILINE | re.DOTALL,
)
if not match:
    raise SystemExit("Missing release notes")
Path(sys.argv[2]).write_text(match.group(1).strip() + "\n")
PY

# Use a draft until the archive has been uploaded and verified. GitHub only
# exposes the release to HACS/Marketplace once it is published.
if ! git ls-remote --exit-code --tags origin "refs/tags/$TAG" >/dev/null 2>&1; then
  if ! git rev-parse -q --verify "$TAG^{commit}" >/dev/null; then
    git tag "$TAG" "$SHA"
  fi
  git push origin "refs/tags/$TAG"
fi
gh release create "$TAG" --repo "$REPO" --verify-tag --draft \
  --title "$TAG" --notes-file "$ASSET_DIR/notes.md" "${ASSETS[@]}"
gh release download "$TAG" --repo "$REPO" --pattern cap_alerts.zip --dir "$ASSET_DIR/verify"
cmp "$ASSET" "$ASSET_DIR/verify/cap_alerts.zip"
gh release edit "$TAG" --repo "$REPO" --draft=false --latest
gh release view "$TAG" --repo "$REPO" --json tagName,isDraft,isPrerelease,assets,url
