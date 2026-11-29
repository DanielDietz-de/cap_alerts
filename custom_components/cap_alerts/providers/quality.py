"""Per-poll completeness, shared by concurrent child requests.

A provider may deliver useful partial data. Completeness is independent of
the result count; only a fully verified poll can establish an all-clear.
Codes are deliberately bounded and never include URLs or personal data.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

_issues: ContextVar[set[str] | None] = ContextVar("cap_poll_issues", default=None)


@contextmanager
def capture_issues() -> Iterator[set[str]]:
    """Capture degradation reports for one independent poll."""
    issues: set[str] = set()
    token = _issues.set(issues)
    try:
        yield issues
    finally:
        _issues.reset(token)


def mark_incomplete(code: str) -> None:
    """Report a missing or unverified component without exposing its URL."""
    if (issues := _issues.get()) is not None:
        issues.add(code)


def current_issues() -> tuple[str, ...]:
    """The current poll's bounded, machine-readable quality flags."""
    return tuple(sorted(_issues.get() or ()))
