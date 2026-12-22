"""Each module must parse on the oldest Python version that we support.

The user's Home Assistant loads the integration, with its own Python version.
CI uses the version in `.python-version` (3.14). `hacs.json` sets the oldest
Home Assistant version, and thus the oldest Python version. If a module uses
syntax that is too new, CI passes but the module cannot be imported on the
user's system. If this occurs in `config_flow.py`, the user cannot set up any
grill.

`hacs.json` permits Home Assistant 2026.11.0, which needs Python 3.14.2. Thus
the oldest version and the CI version are the same now. Keep this test, because
the two can become different. This occurs if we permit an older Home Assistant
version or increase `target-version`.

This problem was almost released once. With `target-version` set to 3.14, `ruff
format` changed `except (A, B):` to `except A, B:` (PEP 758). That is a
SyntaxError before Python 3.14, but lint, format, mypy and all tests passed.

This test reads the version from `.ruff.toml`, so that it always uses the same
version as the formatter.
"""

import ast
import pathlib
import re
import tomllib

import pytest

REPO_ROOT = pathlib.Path(__file__).parent.parent
COMPONENT = REPO_ROOT / "custom_components" / "pitboss"


def _floor() -> tuple[int, int]:
    """Return `target-version` from `.ruff.toml` as (major, minor)."""
    config = tomllib.loads((REPO_ROOT / ".ruff.toml").read_text())
    target = config["target-version"]
    match = re.fullmatch(r"py(\d)(\d+)", target)
    assert match, f"unrecognized target-version: {target}"
    return int(match.group(1)), int(match.group(2))


def test_the_floor_is_not_newer_than_the_home_assistant_version_we_admit():
    """`hacs.json` permits 2026.11.0, which needs Python 3.14.2 or newer."""
    major, minor = _floor()
    assert (major, minor) <= (3, 14), (
        f"target-version is py{major}{minor}, but hacs.json admits Home "
        "Assistant 2026.11.0, which runs on Python 3.14.2. Raising this lets "
        "the formatter emit syntax those users cannot import."
    )


@pytest.mark.parametrize(
    "path",
    sorted(COMPONENT.rglob("*.py")),
    ids=lambda p: p.name,
)
def test_module_parses_on_the_oldest_supported_python(path: pathlib.Path):
    try:
        ast.parse(path.read_text(), filename=str(path), feature_version=_floor())
    except SyntaxError as ex:
        major, minor = _floor()
        pytest.fail(
            f"{path.relative_to(REPO_ROOT)} does not parse on Python "
            f"{major}.{minor}: {ex.msg} (line {ex.lineno})"
        )
