#!/usr/bin/env python3
"""Calculate the CalVer version for the draft release.

This repo uses versions with the format `YYYY.M.PATCH` (CalVer). Release
Drafter understands only SemVer. It reads the last published release as
major.minor.patch and increases the patch number. That is correct during one
month, but it never changes the year or the month. A draft that was opened in
August would stay at `2026.8.N`. `.github/workflows/release-drafter.yml` runs
this script and gives the result to the action in the `version` input, which
replaces the action's own calculation.

If the version is wrong, no check fails. A person sees the error only when the
release is published with the wrong month.

The year and the month come from today's date. The patch number continues from
the last published release only if that release has the same year and month:

    last 2026.8.1, today in August 2026   -> 2026.8.2
    last 2026.8.1, today in November 2026 -> 2026.11.0
    no releases at all, November 2026     -> 2026.11.0

The script intentionally ignores drafts. Release Drafter keeps one open draft
and updates it. Because the patch number depends only on published releases,
the version of the draft does not increase on each push to main.
"""

from __future__ import annotations

import argparse
import re
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import NamedTuple

# A CalVer tag, with an optional prerelease suffix (`2025.1.0b4`). The months
# have no leading zero. The tags in this repo are `2026.8.1`, not `2026.08.1`.
TAG_RE = re.compile(
    r"^v?(?P<year>\d{4})\.(?P<month>\d{1,2})\.(?P<patch>\d+)(?P<pre>\D.*)?$"
)


class Release(NamedTuple):
    """The parts of a CalVer release tag."""

    year: int
    month: int
    patch: int
    prerelease: bool

    @property
    def period(self) -> tuple[int, int]:
        return (self.year, self.month)


def parse_release(tag: str) -> Release | None:
    """Return the parts of a CalVer release tag, or None for a different format."""
    match = TAG_RE.match(tag.strip())
    if not match:
        return None
    return Release(
        year=int(match["year"]),
        month=int(match["month"]),
        patch=int(match["patch"]),
        prerelease=match["pre"] is not None,
    )


def next_version(last_release: str | None, today: datetime) -> str:
    """Return the next CalVer version after last_release, for the date today."""
    release = parse_release(last_release) if last_release else None
    period = (today.year, today.month)

    if release is None or release.period < period:
        # This is the first release of a new month, or there is no previous
        # release that we can use. Start the current month at .0. This is the
        # only result that cannot be the same as an existing tag.
        return f"{period[0]}.{period[1]}.0"

    # The last release has the same month, or a date later than today. Continue
    # from it, so that the version does not decrease. After a prerelease comes
    # the final release with the same patch number (2025.1.0b4 -> 2025.1.0).
    patch = release.patch if release.prerelease else release.patch + 1
    return f"{release.year}.{release.month}.{patch}"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--last-release",
        default="",
        help="Tag name of the last published release; empty if there is none.",
    )
    parser.add_argument(
        "--today",
        default=None,
        help="Override today's date (YYYY-MM-DD). For testing.",
    )
    args = parser.parse_args(argv)

    today = (
        datetime.fromisoformat(args.today).replace(tzinfo=UTC)
        if args.today
        else datetime.now(UTC)
    )
    print(next_version(args.last_release or None, today))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
