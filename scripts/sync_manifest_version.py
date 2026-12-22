#!/usr/bin/env python3
"""Copy the `pytboss` version from requirements.txt to manifest.json.

Dependabot changes only requirements.txt. This script makes the "requirements"
entry in custom_components/pitboss/manifest.json the same. If pytboss is not in
requirements.txt, the script stops with an error and does not change the files.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REQUIREMENTS = ROOT / "requirements.txt"
MANIFEST = ROOT / "custom_components" / "pitboss" / "manifest.json"
PACKAGE = "pytboss"


def pinned_version(requirements_text: str, package: str) -> str:
    match = re.search(
        rf"^{re.escape(package)}==([^\s]+)$", requirements_text, re.MULTILINE
    )
    if not match:
        raise SystemExit(f"Could not find pinned '{package}==' line in {REQUIREMENTS}")
    return match.group(1)


def main() -> int:
    version = pinned_version(REQUIREMENTS.read_text(), PACKAGE)
    manifest = json.loads(MANIFEST.read_text())

    updated = [
        f"{PACKAGE}=={version}" if req.split("==")[0] == PACKAGE else req
        for req in manifest["requirements"]
    ]

    if updated == manifest["requirements"]:
        print(f"manifest.json already in sync ({PACKAGE}=={version})")
        return 0

    manifest["requirements"] = updated
    MANIFEST.write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"Updated manifest.json requirements to {PACKAGE}=={version}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
