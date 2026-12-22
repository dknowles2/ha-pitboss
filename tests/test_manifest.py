"""Check that the Bluetooth matchers in the manifest agree with pytboss."""

import json
import pathlib

from pytboss import grills

MANIFEST = (
    pathlib.Path(__file__).parent.parent
    / "custom_components"
    / "pitboss"
    / "manifest.json"
)


def _supported_boards() -> set[str]:
    """Return the boards that have one or more models in the config flow.

    This uses a private pytboss object, because no public function lists the
    board names. `get_grills()` with no filter returns one item for each model,
    and does not show the older board of a model that has two.
    """
    names = {grill["control_board"]["name"] for grill in grills._get_grills().values()}
    return {name for name in names if any(grills.get_grills(control_board=name))}


def test_bluetooth_matchers_track_the_catalogue() -> None:
    """Each supported board has a matcher, and each matcher has a supported board.

    The two errors have occurred. A matcher for a board with no supported model
    let users start a flow that stopped with unknown_grill. Five supported
    boards had no matcher, so those grills were never discovered.
    """
    manifest = json.loads(MANIFEST.read_text())
    matchers = {entry["local_name"] for entry in manifest["bluetooth"]}
    expected = {f"{board}-*" for board in _supported_boards()}
    assert matchers == expected
