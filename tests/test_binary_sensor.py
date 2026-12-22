from collections.abc import Awaitable, Callable
from dataclasses import replace
from unittest.mock import Mock

import pytest
from conftest import get_entity
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import MockConfigEntry

from custom_components.pitboss.binary_sensor import (
    ENTITY_DESCRIPTIONS,
    PROBE_ERROR_KEYS,
    BinarySensor,
)
from custom_components.pitboss.const import DOMAIN
from custom_components.pitboss.coordinator import PitBossDataUpdateCoordinator


def _entity_id(name: str) -> str:
    return f"binary_sensor.mygrill_{name.lower().replace(' ', '_')}"


# These names are literals. If we used `probe_label` here, a wrong label would
# not fail the test.
PROBE_ERROR_NAMES = {"err1": "MPC error", "err2": "P2 error", "err3": "P3 error"}


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_creates_all_entities(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    await mock_add_config_entry()
    for description in ENTITY_DESCRIPTIONS:
        # The probe error sensors have no name in their description. The entity
        # sets `_attr_name` from the port label.
        if description.key in PROBE_ERROR_KEYS:
            name = PROBE_ERROR_NAMES[description.key]
        else:
            assert isinstance(description.name, str)
            name = description.name
        entity_id = _entity_id(name)
        assert hass.states.get(entity_id) is not None, entity_id


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_is_on_no_data(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    await mock_add_config_entry()
    state = hass.states.get(_entity_id("MPC error"))
    assert state is not None
    assert state.state == "unavailable"

    entity = get_entity(hass, "binary_sensor", _entity_id("MPC error"), BinarySensor)
    assert entity.is_on is None


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_is_on_with_data(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data({"err1": True, "motorState": False})
    await hass.async_block_till_done()
    probe_1_error = hass.states.get(_entity_id("MPC error"))
    auger = hass.states.get(_entity_id("Auger"))
    assert probe_1_error is not None
    assert auger is not None
    assert probe_1_error.state == "on"
    assert auger.state == "off"


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_fan_and_igniter_report_their_state(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    """pytboss decodes the two values, and the integration makes entities for them."""
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data({"fanState": True, "hotState": False})
    await hass.async_block_till_done()

    fan = hass.states.get(_entity_id("Fan"))
    igniter = hass.states.get(_entity_id("Igniter"))
    assert fan is not None
    assert igniter is not None
    assert fan.state == "on"
    assert igniter.state == "off"


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_connectivity_reports_offline_instead_of_vanishing(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    """The sensor stays available when the grill is disconnected."""
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    mock_pitboss.is_connected.return_value = True
    coordinator.async_set_updated_data({})
    await hass.async_block_till_done()
    state = hass.states.get(_entity_id("Connectivity"))
    assert state is not None
    assert state.state == "on"

    mock_pitboss.is_connected.return_value = False
    coordinator.async_set_updated_data({})
    await hass.async_block_till_done()
    state = hass.states.get(_entity_id("Connectivity"))
    assert state is not None
    assert state.state == "off"


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_connectivity_follows_the_grill_not_just_the_socket(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    """The sensor is off when the transport is connected but the grill is silent.

    With the cloud protocol, `is_connected()` only shows that the socket to the
    vendor's relay is open. The relay keeps it open when the grill is off. The
    sensor must also check that the polls are successful.
    """
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    mock_pitboss.is_connected.return_value = True
    coordinator.async_set_updated_data({})
    await hass.async_block_till_done()
    state = hass.states.get(_entity_id("Connectivity"))
    assert state is not None
    assert state.state == "on"

    coordinator.async_set_update_error(TimeoutError("grill gone"))
    await hass.async_block_till_done()
    state = hass.states.get(_entity_id("Connectivity"))
    assert state is not None
    assert state.state == "off"


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_a_target_reached_sensor_per_probe(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    """PBV4PS2 has two probes, so there is no third or fourth sensor."""
    await mock_add_config_entry()
    assert hass.states.get(_entity_id("MPC target reached")) is not None
    assert hass.states.get(_entity_id("P2 target reached")) is not None
    assert hass.states.get(_entity_id("P3 target reached")) is None


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_target_reached_follows_the_probe(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]

    coordinator.async_set_updated_data({"p1Temp": 70, "p1Target": 165})
    await hass.async_block_till_done()
    state = hass.states.get(_entity_id("MPC target reached"))
    assert state is not None
    assert state.state == "off"

    coordinator.async_set_updated_data({"p1Temp": 165, "p1Target": 165})
    await hass.async_block_till_done()
    state = hass.states.get(_entity_id("MPC target reached"))
    assert state is not None
    assert state.state == "on"


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_target_reached_is_off_rather_than_unknown(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    """The sensor is `off` when there is no probe or no target.

    An automation that waits for a change from off to on cannot start from
    `unknown`.
    """
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]

    # The probe is plugged in, but there is no target.
    coordinator.async_set_updated_data({"p2Temp": 70})
    await hass.async_block_till_done()
    state = hass.states.get(_entity_id("P2 target reached"))
    assert state is not None
    assert state.state == "off"

    # There is a target, but no probe in the port.
    coordinator.restored_targets[2] = 165
    coordinator.async_set_updated_data({"p2Temp": None})
    await hass.async_block_till_done()
    state = hass.states.get(_entity_id("P2 target reached"))
    assert state is not None
    assert state.state == "off"


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_target_reached_uses_a_target_the_grill_does_not_report(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    """The sensor works for the probes that the grill gives no signal for."""
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.restored_targets[2] = 165

    coordinator.async_set_updated_data({"p2Temp": 164})
    await hass.async_block_till_done()
    state = hass.states.get(_entity_id("P2 target reached"))
    assert state is not None
    assert state.state == "off"

    coordinator.async_set_updated_data({"p2Temp": 166})
    await hass.async_block_till_done()
    state = hass.states.get(_entity_id("P2 target reached"))
    assert state is not None
    assert state.state == "on"


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_meat_probe_control_sensor(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    """PBV4PS2 has a control port, so the sensor is `on`."""
    await mock_add_config_entry()
    state = hass.states.get(_entity_id("Meat probe control"))
    assert state is not None
    assert state.state == "on"


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_meat_probe_control_sensor_without_a_control_port(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    """The sensor is `off` for a grill without a control port.

    This module sets `model` with a parameter, so this test replaces the spec.
    """
    mock_pitboss.spec = replace(mock_pitboss.spec, has_mpc=False)

    await mock_add_config_entry()

    state = hass.states.get(_entity_id("Meat probe control"))
    assert state is not None
    assert state.state == "off"


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_meat_probe_control_stays_available_while_disconnected(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    """The value depends on the model, not on the connection."""
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    mock_pitboss.is_connected.return_value = False
    coordinator.async_set_updated_data({})
    await hass.async_block_till_done()

    state = hass.states.get(_entity_id("Meat probe control"))
    assert state is not None
    assert state.state == "on"


@pytest.mark.parametrize("model", ["PB850CS2"])
async def test_a_flag_the_board_never_reports_gets_no_entity(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    """There is no "Startup error" sensor for PBM2, which does not report `erL`.

    If the sensor existed, it would always be unknown. `erL` is the only flag
    that some boards do not report now. The code asks the board, so a change to
    the pytboss definitions needs no change here.
    """
    await mock_add_config_entry()
    assert hass.states.get(_entity_id("Startup error")) is None
    # The other sensors must still exist.
    assert hass.states.get(_entity_id("Fan error")) is not None
    assert hass.states.get(_entity_id("Igniter error")) is not None


@pytest.mark.parametrize("model", ["PB850CS2"])
async def test_the_stale_row_from_an_earlier_release_is_removed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    """The integration removes an old `startup_error` entity from the registry.

    Existing installations already have this entity. If we only stop creating
    it, Home Assistant keeps the registry entry and shows it as unavailable.
    The user would then have to delete it. This test adds the entry first,
    because the code runs only when the entry exists.
    """
    registry = er.async_get(hass)
    mock_config_entry.add_to_hass(hass)
    stale = registry.async_get_or_create(
        "binary_sensor",
        DOMAIN,
        f"erL_{mock_config_entry.unique_id}",
        suggested_object_id="mygrill_startup_error",
        config_entry=mock_config_entry,
    )
    assert registry.async_get(stale.entity_id) is not None

    await mock_add_config_entry()

    assert registry.async_get(stale.entity_id) is None
    # The entity stays for a flag that the board reports.
    assert (
        registry.async_get_entity_id(
            "binary_sensor", DOMAIN, f"fanErr_{mock_config_entry.unique_id}"
        )
        is not None
    )


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_target_reached_ignores_a_target_at_the_minimum(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    """The sensor stays off when a probe is plugged into a cold grill.

    The board reports 50 °F as the target of a probe that has no target. A
    probe at room temperature is warmer than that. Before the correction, the
    sensor came on as soon as the user plugged in a probe.
    """
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    mock_pitboss.is_connected.return_value = True

    coordinator.async_set_updated_data(
        {"isFahrenheit": True, "p1Target": 50, "p1Temp": 77}
    )
    await hass.async_block_till_done()
    state = hass.states.get(_entity_id("MPC target reached"))
    assert state is not None
    assert state.state == "off"

    coordinator.async_set_updated_data(
        {"isFahrenheit": True, "p1Target": 145, "p1Temp": 150}
    )
    await hass.async_block_till_done()
    state = hass.states.get(_entity_id("MPC target reached"))
    assert state is not None
    assert state.state == "on"
