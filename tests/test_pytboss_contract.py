"""Check that this integration and pytboss agree.

The other tests use a mock of `pytboss.api.PitBoss`, with state dictionaries
that we wrote by hand. Those tests are fast, but they cannot find a change in
pytboss. For example, pytboss could rename a key or stop reporting it for some
board. No test would fail, and a user would see an entity that is always
unknown.

These tests use the real library. They do not test the transports, because that
needs a grill. They check the two items that are most likely to become
different when the two repos have separate releases.
"""

from typing import get_type_hints

import pytest
from pytboss import grills
from pytboss.grills import StateDict

from custom_components.pitboss.binary_sensor import (
    ENTITY_DESCRIPTIONS as BINARY_SENSOR_DESCRIPTIONS,
)
from custom_components.pitboss.sensor import PROBE_ENTITY_DESCRIPTIONS

# The state keys that this integration reads. Keep this list as a literal. If
# we made it from the source code, it would change together with the code, and
# the test could not find a difference between the two repos.
STATE_KEYS_READ = frozenset(
    {
        "erL",
        "err1",
        "err2",
        "err3",
        "fanErr",
        "fanState",
        "grillSetTemp",
        "grillTemp",
        "highTempErr",
        "hotErr",
        "hotState",
        "isFahrenheit",
        "lightState",
        "moduleIsOn",
        "motorErr",
        "motorState",
        "noPellets",
        "p1Temp",
        "p2Temp",
        "p3Temp",
        "p4Temp",
        "primeState",
        "recipeStep",
        "recipeTime",
    }
)

# `probe_target` reads `pNTarget` for all probes, but pytboss reports only the
# targets of probes 1 and 2. We read the others intentionally. If a new version
# of pytboss reports them, no change is necessary here. This list shows which
# keys the test below does not check.
PROBE_TARGET_KEYS_READ_BUT_NEVER_EMITTED = frozenset({"p3Target", "p4Target"})


def test_every_state_key_the_integration_reads_is_declared_by_pytboss() -> None:
    """Find a renamed or removed key here, before a user sees the error."""
    declared = set(get_type_hints(StateDict))
    assert STATE_KEYS_READ <= declared, (
        "these keys are read by the integration but no longer declared by "
        f"pytboss's StateDict: {sorted(STATE_KEYS_READ - declared)}"
    )


def test_the_probe_target_keys_we_tolerate_missing_are_still_missing() -> None:
    """This test fails when pytboss starts to report a target for probe 3 or 4.

    That is not an error, but it is time to examine the list above.
    `probe_target` already uses a target from the board before the one from the
    grill's own store.
    """
    declared = set(get_type_hints(StateDict))
    assert not (PROBE_TARGET_KEYS_READ_BUT_NEVER_EMITTED & declared), (
        "pytboss now declares a probe target this integration assumed was "
        "never reported; check `probe_target`'s ordering still makes sense"
    )


def test_every_binary_sensor_key_is_a_field_pytboss_declares() -> None:
    """Each description uses a key that pytboss declares.

    If a key is wrong, `emits()` returns False for all boards, and the entity
    is never created. No error occurs, so the problem is hard to see. This test
    finds a wrong key in a new description.
    """
    declared = set(get_type_hints(StateDict))
    keyed = {d.key for d in BINARY_SENSOR_DESCRIPTIONS}
    assert keyed <= declared, (
        "binary sensor descriptions keyed to fields pytboss does not "
        f"declare: {sorted(keyed - declared)}"
    )


def test_every_binary_sensor_description_is_reachable_on_some_board() -> None:
    """Each description uses a key that one or more boards report.

    `StateDict` can declare a field that no board reports, because pytboss
    removes some fields for some boards. A new version can also remove a field
    for all of them. No user could then get the entity.
    """
    boards = {g.control_board.name: g.control_board for g in grills.get_grills()}
    unreachable = [
        d.key
        for d in BINARY_SENSOR_DESCRIPTIONS
        if not any(b.emits(d.key) for b in boards.values())
    ]
    assert not unreachable, (
        f"no catalogued board reports these, so the entities are never "
        f"created for anyone: {sorted(unreachable)}"
    )


@pytest.mark.parametrize("grill", grills.get_grills(), ids=lambda g: g.name)
def test_every_probe_the_grill_declares_can_actually_be_reported(
    grill: grills.Grill,
) -> None:
    """The board reports each probe that is enabled by default.

    `meat_probes` comes from the model, and sets which probe sensors are
    enabled. The parsing routine of the board sets which probes it can report.
    If the two do not agree, a grill gets an enabled sensor that is always
    unknown.
    """
    board = grill.control_board
    probes = grill.meat_probes or 0
    for description in PROBE_ENTITY_DESCRIPTIONS:
        if description.probe_number > probes:
            continue
        assert board.emits(description.key), (
            f"{grill.name} declares {probes} meat probes, so probe "
            f"{description.probe_number} ships enabled, but board "
            f"{board.name} never reports {description.key}"
        )
