#!/usr/bin/env python3
"""Verify the HA-aligned fork version, compatibility floor and release metadata."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_VERSION = re.compile(r"(20[0-9]{2})\.(0?[1-9]|1[0-2])\.(0|[1-9][0-9]*)\Z")


def parse_version(value: str) -> tuple[int, int, int]:
    match = _VERSION.fullmatch(value)
    if match is None or value.split(".")[1].startswith("0"):
        raise ValueError(f"Expected canonical YYYY.M.PATCH version, got {value!r}")
    year, month, patch = (int(part) for part in match.groups())
    return year, month, patch


def pinned_core(path: Path) -> str:
    pins = re.findall(r"^homeassistant==([^\s]+)$", path.read_text(), re.MULTILINE)
    if len(pins) != 1:
        raise ValueError(f"Exactly one Home Assistant pin required in {path.name}")
    return pins[0]


def check(expected: str | None = None) -> str:
    manifest = json.loads(
        (ROOT / "custom_components/cap_alerts/manifest.json").read_text()
    )
    hacs = json.loads((ROOT / "hacs.json").read_text())
    version = manifest["version"]
    release = parse_version(version)
    if expected is not None and version != expected:
        raise ValueError("Requested version differs from manifest version")
    reference = parse_version(pinned_core(ROOT / "requirements_smoke.txt"))
    baseline = parse_version(pinned_core(ROOT / "requirements_test.txt"))
    floor = parse_version(hacs["homeassistant"])
    if release[:2] != reference[:2]:
        raise ValueError("Release family must match the smoke-tested HA Core family")
    if floor > min(reference, baseline):
        raise ValueError("Declared compatibility floor exceeds a tested HA Core")
    if not hacs.get("hide_default_branch") or not hacs.get("zip_release"):
        raise ValueError("Marketplace/HACS must install versioned ZIP releases")
    if hacs.get("filename") != "cap_alerts.zip":
        raise ValueError("Unexpected release asset name")
    if not re.search(
        rf"^## {re.escape(version)}(?: |$)",
        (ROOT / "CHANGELOG.md").read_text(),
        re.MULTILINE,
    ):
        raise ValueError("Release version missing from CHANGELOG.md")
    return version


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected")
    args = parser.parse_args()
    try:
        version = check(args.expected)
    except ValueError as exc:
        parser.error(str(exc))
    print(version)


if __name__ == "__main__":
    main()
