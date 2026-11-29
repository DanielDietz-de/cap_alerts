# Fork release policy

The fork uses the Home Assistant reference Core release family
`YYYY.M` plus an independent sequential patch number. For example,
`2026.11.1` is the first fork release on the 2026.11 train; fixes become
`2026.11.2`, and the next train starts at `2026.12.1` only after its Core
pin and smoke test have been updated and passed. Do not equate the fork's
patch number with the Core patch number.

Three distinct versions are tracked:

- `manifest.json:version`: the fork's user-facing version.
- `hacs.json:homeassistant`: the minimum supported Home Assistant Core.
- `requirements_smoke.txt`: the exact reference Core version; the full
  pytest suite also tests the lockstep Core/plugin pair in
  `requirements_test.txt` and the CI floor in `hacs.json`.

CI validates this metadata and tests all three. Every release requires
a merged main commit with passing CI and a matching manifest/changelog.
The release workflow verifies the exact commit and creates a named tag
and ZIP archive containing only the integration files. It refuses to
overwrite an existing version or publish a mismatched tag. Marketplace
and HACS must use versioned releases, not branch hashes. Use the
Release workflow manually with the manifest version once all reviews
are accepted. Existing versions remain available for rollback.

For the next release, update the Core pin if changing the release train,
edit the manifest version and changelog in the PR, run
`python scripts/check_release_version.py` and the test suite, then merge
through the standard review gates. Do not publish unreviewed changes.
