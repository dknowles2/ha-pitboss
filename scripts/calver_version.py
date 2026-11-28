#!/usr/bin/env python3
"""Resolve the CalVer version Release Drafter should put on the draft release.

This repo versions releases as `YYYY.M.PATCH` (CalVer), but Release Drafter
only understands SemVer: it reads the last published release, treats the three
components as major/minor/patch, and increments the patch. That is right
within a month and wrong the moment the month turns over -- the year and month
never roll forward on their own, so a draft opened in August stays `2026.8.N`
however long it sits there. `.github/workflows/release-drafter.yml` calls this
script and passes the answer to the action's `version` input, which overrides
that calculation.

Nothing fails when this drifts: the draft is created, CI is green, and the
wrong version only surfaces when someone publishes the release and the tag
claims a month that ended months ago.

The period comes from today's date, and the patch continues the last published
release only when that release is in the same period:

    last 2026.8.1, today in August 2026   -> 2026.8.2
    last 2026.8.1, today in November 2026 -> 2026.11.0
    no releases at all, November 2026     -> 2026.11.0

Drafts are deliberately not consulted. Release Drafter resolves against the
last *published* release and keeps updating the one open draft, so basing the
patch on published releases is what keeps the version stable while the draft
accumulates changes, rather than climbing on every push to main.
"""

from __future__ import annotations

import argparse
import re
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import NamedTuple

# A CalVer tag, with an optional prerelease suffix (`2025.1.0b4`). Months are
# not zero padded -- the tags in this repo are `2026.8.1`, not `2026.08.1`.
TAG_RE = re.compile(
    r"^v?(?P<year>\d{4})\.(?P<month>\d{1,2})\.(?P<patch>\d+)(?P<pre>\D.*)?$"
)


class Release(NamedTuple):
    """The parts of a parsed CalVer release tag."""

    year: int
    month: int
    patch: int
    prerelease: bool

    @property
    def period(self) -> tuple[int, int]:
        return (self.year, self.month)


def parse_release(tag: str) -> Release | None:
    """Parse a CalVer release tag, or return None if it isn't one."""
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
    """Return the CalVer version that follows last_release as of today."""
    release = parse_release(last_release) if last_release else None
    period = (today.year, today.month)

    if release is None or release.period < period:
        # First release of a new month -- or no usable previous release to
        # continue from, in which case starting the current month at .0 is the
        # only answer that can't duplicate an existing tag.
        return f"{period[0]}.{period[1]}.0"

    # Same month, or a release already dated ahead of the clock: continue from
    # it rather than moving the version backwards. A prerelease is continued by
    # the final release of the same patch (2025.1.0b4 -> 2025.1.0).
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
