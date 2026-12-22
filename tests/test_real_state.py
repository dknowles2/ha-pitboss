"""Test the entities with states that pytboss made.

The other tests use dictionaries that we wrote by hand, for example
`{"isFahrenheit": True, "grillTemp": 275}`. They are good for incomplete or
incorrect frames, but no real grill sends such data.

`pytboss.testing.build_state` makes the two frames for a grill and parses them
with the routine of its board. The result has the real fields and types, and
the real differences between boards.

There is one model for each group of boards. We selected boards that have
unusual behavior: a board without `erL`, two boards whose vendor routine reads
a field from the wrong bytes, and boards that convert to Celsius.
"""

from collections.abc import Awaitable, Callable

import pytest
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from pytboss import testing
from pytboss.grills import Grill
from pytest_homeassistant.common import MockConfigEntry

from custom_components.pitboss.const import DOMAIN
from custom_components.pitboss.coordinator import PitBossDataUpdateCoordinator

# One model for each control board. The boards have these differences. PBM2
# does not report `erL` or the smoker field. The routines for LBL read a grill
# temperature from the wrong bytes. PBA and PBE do not convert two fields. PBV2
# has three probes, not two.
MODELS = [
    "PB1100PSC2",  # PBL
    "PB1500NXW",  # PBM2
    "PB1600 PSE",  # PBD
    "PB1150PS3",  # PBA
    "PB1100HTC",  # PBE
    "LG0800BL",  # LBL
    "PB1020DX",  # PBL3
    "PBV3 M",  # PBV2
    "PB1100SPW2",  # PBC2
]

pytestmark = pytest.mark.parametrize("model", MODELS)


async def test_the_grill_reads_back_what_the_board_reported(
    hass: HomeAssistant,
    spec: Grill,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    """A grill that is on gives correct values for each group of boards.

    The chamber temperature is the most important value. The vendor's routine
    for LBL and LFS reads it from the wrong bytes of the status reply. Thus
    pytboss removes it there, and it must come from the temperatures reply. A
    dictionary written by hand cannot show this problem.
    """
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data(
        testing.build_state(
            spec,
            moduleIsOn=True,
            isFahrenheit=True,
            grillTemp=275,
            grillSetTemp=250,
        )
    )
    await hass.async_block_till_done()

    climate = hass.states.get("climate.mygrill_grill_temperature")
    assert climate is not None
    assert climate.state == "heat"
    assert climate.attributes["current_temperature"] == 275.0
    assert climate.attributes["temperature"] == 250.0


async def test_a_cold_grill_reads_off_rather_than_unknown(
    hass: HomeAssistant,
    spec: Grill,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data(
        testing.build_state(spec, moduleIsOn=False, isFahrenheit=True)
    )
    await hass.async_block_till_done()

    climate = hass.states.get("climate.mygrill_grill_temperature")
    assert climate is not None
    assert climate.state == "off"
    power = hass.states.get("switch.mygrill_module_power")
    assert power is not None
    assert power.state == STATE_OFF


async def test_no_entity_sits_unknown_on_a_full_report(
    hass: HomeAssistant,
    spec: Grill,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    """Each entity has a value when the board reports all its fields.

    If an entity has no value, it reads a field that the board never sends.
    This occurred with the "Startup error" sensor on PBM grills (#391), and a
    user found it, not a test.
    """
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data(
        testing.build_state(
            spec, moduleIsOn=True, isFahrenheit=True, grillTemp=275, grillSetTemp=250
        )
    )
    await hass.async_block_till_done()

    # Some entities correctly have no value here. Their values do not come from
    # the state frame:
    #   * A button has no state until it is pressed.
    #   * The controller diagnostics and the firmware version come from other
    #     calls (`Sys.GetInfo` and `get_firmware_version`). The mocked API
    #     returns no data for them.
    #   * A probe target is empty until a user sets it, and the target-reached
    #     sensor then has nothing to compare.
    exempt = (
        "sensor.mygrill_controller_uptime",
        "sensor.mygrill_controller_free_memory",
        "sensor.mygrill_firmware_version",
    )
    stuck = [
        state.entity_id
        for state in hass.states.async_all()
        if not state.entity_id.startswith("button.")
        and state.entity_id not in exempt
        and not state.entity_id.endswith(("_target", "_target_reached"))
        and state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE)
    ]
    assert not stuck, f"{spec.name}: entities with no value from a full report: {stuck}"


async def test_the_error_flags_the_board_reports_all_read_off(
    hass: HomeAssistant,
    spec: Grill,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    """All error sensors are off for a grill without errors.

    The boards have different flags. For example, PBM and PBM2 have no `erL`.
    The test uses the flags that the board reports, not a fixed list.
    """
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    state = testing.build_state(spec, moduleIsOn=True, isFahrenheit=True)
    coordinator.async_set_updated_data(state)
    await hass.async_block_till_done()

    errors = [
        s
        for s in hass.states.async_all("binary_sensor")
        if "err" in s.entity_id or "error" in s.entity_id
    ]
    assert errors, f"{spec.name}: no error sensors were created at all"
    for sensor in errors:
        assert sensor.state == STATE_OFF, f"{sensor.entity_id} is {sensor.state}"


async def test_a_reported_fault_reaches_the_entity(
    hass: HomeAssistant,
    spec: Grill,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    """The same sensors come on when the board sets a flag."""
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data(
        testing.build_state(spec, moduleIsOn=True, isFahrenheit=True, noPellets=True)
    )
    await hass.async_block_till_done()

    no_pellets = hass.states.get("binary_sensor.mygrill_no_pellets")
    assert no_pellets is not None
    assert no_pellets.state == STATE_ON
