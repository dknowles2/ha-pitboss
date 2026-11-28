"""Tests for scripts/calver_version.py.

The failure this guards against is a draft release that keeps the month it was
opened in: Release Drafter increments the last published release as SemVer, so
nothing in the action itself ever rolls `2026.8.N` forward to November.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from scripts.calver_version import main, next_version, parse_release


def _day(iso: str) -> datetime:
    return datetime.fromisoformat(iso).replace(tzinfo=UTC)


@pytest.mark.parametrize(
    ("last_release", "today", "expected"),
    [
        # Same month as the last release: continue its patch, which is what
        # Release Drafter would have done unaided.
        ("2026.8.1", "2026-08-20", "2026.8.2"),
        ("2026.8.0", "2026-08-04", "2026.8.1"),
        # A later month: new period, patch back to zero. This is the case the
        # action gets wrong -- it would say 2026.8.2 here.
        ("2026.8.1", "2026-11-28", "2026.11.0"),
        ("2026.8.1", "2026-09-01", "2026.9.0"),
        # Across a year boundary, and into a two-digit month.
        ("2025.12.1", "2026-01-15", "2026.1.0"),
        ("2026.9.0", "2026-10-02", "2026.10.0"),
        # Already-published months are never revisited, and a `v` prefix or
        # surrounding whitespace from the API doesn't change the answer.
        ("v2026.8.1", "2026-08-20", "2026.8.2"),
        ("  2026.8.1\n", "2026-08-20", "2026.8.2"),
        # A prerelease is continued by the final release of the same patch.
        ("2025.1.0b4", "2025-01-30", "2025.1.0"),
        ("2025.1.0b4", "2025-02-02", "2025.2.0"),
        # No previous release, or one this scheme can't read: start the
        # current month, the only answer that can't collide with a tag.
        (None, "2026-11-28", "2026.11.0"),
        ("", "2026-11-28", "2026.11.0"),
        ("not-a-version", "2026-11-28", "2026.11.0"),
        ("1.2.3", "2026-11-28", "2026.11.0"),
    ],
)
def test_next_version(last_release: str | None, today: str, expected: str) -> None:
    """The period follows the clock; the patch follows the last release."""
    assert next_version(last_release, _day(today)) == expected


def test_release_dated_ahead_of_the_clock_is_not_moved_backwards() -> None:
    """A version already ahead of today keeps its period rather than regressing.

    Only reachable if a release was cut with a hand-picked version, but the
    answer still has to be a version that doesn't already exist.
    """
    assert next_version("2026.12.0", _day("2026-11-28")) == "2026.12.1"


def test_parse_release_reads_the_tags_this_repo_has_published() -> None:
    """Months are not zero padded, and a prerelease suffix is recognised."""
    assert parse_release("2026.8.1") == (2026, 8, 1, False)
    assert parse_release("2024.10.0") == (2024, 10, 0, False)
    assert parse_release("2025.1.0b4") == (2025, 1, 0, True)
    assert parse_release("2026.08.1") == (2026, 8, 1, False)
    assert parse_release("main") is None


def test_main_prints_the_version(capsys: pytest.CaptureFixture[str]) -> None:
    """The workflow reads this off stdout, so it is one bare line."""
    assert main(["--last-release", "2026.8.1", "--today", "2026-11-28"]) == 0
    assert capsys.readouterr().out == "2026.11.0\n"


def test_main_without_a_previous_release(capsys: pytest.CaptureFixture[str]) -> None:
    """`gh release view` prints nothing when the repo has no releases."""
    assert main(["--last-release", "", "--today", "2026-11-28"]) == 0
    assert capsys.readouterr().out == "2026.11.0\n"
