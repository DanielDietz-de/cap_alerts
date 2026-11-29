"""Calendar-version policy and release metadata cannot silently drift."""

import pytest

from scripts.check_release_version import check, parse_version


@pytest.mark.parametrize(
    "version,expected",
    [
        ("2026.11.1", (2026, 11, 1)),
        ("2027.1.0", (2027, 1, 0)),
    ],
)
def test_valid_calendar_version(version, expected):
    assert parse_version(version) == expected


@pytest.mark.parametrize(
    "version",
    [
        "0.9.0-alpha.4",
        "2026.13.1",
        "2026.00.1",
        "2026.01.1",
        "2026.11.01",
        "v2026.11.1",
    ],
)
def test_invalid_calendar_version(version):
    with pytest.raises(ValueError):
        parse_version(version)


def test_current_metadata_and_requested_version():
    actual = check()
    assert check(actual) == actual
    with pytest.raises(ValueError, match="differs"):
        check("2000.1.0")
