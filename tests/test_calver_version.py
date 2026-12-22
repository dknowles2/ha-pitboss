"""Tests for scripts/calver_version.py.

Release Drafter reads the last release as SemVer and increases the patch
number. It never changes the month. Without the script, a draft would stay at
`2026.8.N` in November.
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
        # The same month as the last release. Increase the patch number, as
        # Release Drafter does.
        ("2026.8.1", "2026-08-20", "2026.8.2"),
        ("2026.8.0", "2026-08-04", "2026.8.1"),
        # A later month. Use the new month and set the patch to zero. Release
        # Drafter would give 2026.8.2 here, which is wrong.
        ("2026.8.1", "2026-11-28", "2026.11.0"),
        ("2026.8.1", "2026-09-01", "2026.9.0"),
        # A new year, after a two-digit month.
        ("2025.12.1", "2026-01-15", "2026.1.0"),
        ("2026.9.0", "2026-10-02", "2026.10.0"),
        # A `v` prefix or spaces around the tag do not change the result.
        ("v2026.8.1", "2026-08-20", "2026.8.2"),
        ("  2026.8.1\n", "2026-08-20", "2026.8.2"),
        # After a prerelease comes the final release with the same patch
        # number.
        ("2025.1.0b4", "2025-01-30", "2025.1.0"),
        ("2025.1.0b4", "2025-02-02", "2025.2.0"),
        # There is no previous release, or its tag has a different format.
        # Start the current month at zero. This is the only result that cannot
        # be the same as an existing tag.
        (None, "2026-11-28", "2026.11.0"),
        ("", "2026-11-28", "2026.11.0"),
        ("not-a-version", "2026-11-28", "2026.11.0"),
        ("1.2.3", "2026-11-28", "2026.11.0"),
    ],
)
def test_next_version(last_release: str | None, today: str, expected: str) -> None:
    """The month comes from today's date. The patch comes from the last release."""
    assert next_version(last_release, _day(today)) == expected


def test_release_dated_ahead_of_the_clock_is_not_moved_backwards() -> None:
    """A release with a date later than today does not go back to an earlier month.

    This can occur only if a person selected the version of a release. The
    result must still be a version that does not exist.
    """
    assert next_version("2026.12.0", _day("2026-11-28")) == "2026.12.1"


def test_parse_release_reads_the_tags_this_repo_has_published() -> None:
    """Months have no leading zero, and a prerelease suffix is accepted."""
    assert parse_release("2026.8.1") == (2026, 8, 1, False)
    assert parse_release("2024.10.0") == (2024, 10, 0, False)
    assert parse_release("2025.1.0b4") == (2025, 1, 0, True)
    assert parse_release("2026.08.1") == (2026, 8, 1, False)
    assert parse_release("main") is None


def test_main_prints_the_version(capsys: pytest.CaptureFixture[str]) -> None:
    """The workflow reads the output, so it must contain only the version."""
    assert main(["--last-release", "2026.8.1", "--today", "2026-11-28"]) == 0
    assert capsys.readouterr().out == "2026.11.0\n"


def test_main_without_a_previous_release(capsys: pytest.CaptureFixture[str]) -> None:
    """`gh release view` prints nothing when the repo has no releases."""
    assert main(["--last-release", "", "--today", "2026-11-28"]) == 0
    assert capsys.readouterr().out == "2026.11.0\n"
