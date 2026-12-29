from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import timedelta
from math import floor
from typing import cast
from unittest.mock import Mock

import pytest
from conftest import get_entity
from homeassistant.components.climate.const import HVACAction, HVACMode
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from pytboss.grills import StateDict
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.pitboss.climate import GrillClimate
from custom_components.pitboss.const import DOMAIN, MCU_SETTLE_SECONDS
from custom_components.pitboss.coordinator import PitBossDataUpdateCoordinator

ENTITY_ID = "climate.mygrill_grill_temperature"


# For PB2180LK, min_temp is "Smoke", which is None in the spec. The limits come
# only from the setpoint list. The first value in its list is 160, which is the
# real minimum of the board.
@pytest.mark.parametrize("model,want", [("PBV4PS2", 130), ("PB2180LK", 160)])
async def test_min_temp(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    want: float,
) -> None:
    await mock_add_config_entry()
    temps = hass.states.get(ENTITY_ID)
    assert temps is not None
    assert temps.attributes["min_temp"] == want


@pytest.mark.parametrize("model,want", [("PBV4PS2", 420), ("PB2180LK", 500)])
async def test_max_temp(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    want: float,
) -> None:
    await mock_add_config_entry()
    temps = hass.states.get(ENTITY_ID)
    assert temps is not None
    assert temps.attributes["max_temp"] == want


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_target_temperature_step(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]

    coordinator.async_set_updated_data({"isFahrenheit": True})
    await hass.async_block_till_done()
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes["target_temp_step"] == 5.0

    coordinator.async_set_updated_data({"isFahrenheit": False})
    await hass.async_block_till_done()
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes["target_temp_step"] == 1.0


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_current_and_target_temperature(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]

    # There is no data yet. The entity is unavailable and has no such
    # attributes.
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes.get("current_temperature") is None
    assert state.attributes.get("temperature") is None

    coordinator.async_set_updated_data(
        {"grillTemp": 225, "grillSetTemp": 250, "isFahrenheit": True}
    )
    await hass.async_block_till_done()
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes["current_temperature"] == 225.0
    assert state.attributes["temperature"] == 250.0


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_a_null_reading_is_unknown_not_a_crash(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    """The temperature is unknown when the board sends 960, "no reading".

    The `convertTemperature` routine changes 960 to None for the chamber sensor
    and for an unplugged probe. Before the correction, float() raised an error
    on each state update while the sensor was disconnected.
    """
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]

    coordinator.async_set_updated_data(
        cast(StateDict, {"grillTemp": None, "grillSetTemp": None, "isFahrenheit": True})
    )
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes.get("current_temperature") is None
    assert state.attributes.get("temperature") is None


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_absent_unit_flag_reads_as_fahrenheit(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    """The unit is Fahrenheit when the state has no isFahrenheit flag.

    On most boards, only the temperatures frame contains the flag. pytboss uses
    Fahrenheit as the default when it rounds setpoints. The entity must use the
    same default, or the unit that we show and the unit that we send are
    different.
    """
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data({"moduleIsOn": True, "grillSetTemp": 250})
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    # This is the step for Fahrenheit. The step for Celsius is 1.0.
    assert state.attributes["target_temp_step"] == 5.0


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_set_temperature_noop_without_temperature_kwarg(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    await mock_add_config_entry()
    entity = get_entity(hass, "climate", ENTITY_ID, GrillClimate)
    await entity.async_set_temperature()
    mock_pitboss.set_grill_temperature.assert_not_awaited()


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_set_hvac_mode_heat_is_a_safety_noop(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data({"moduleIsOn": False})
    await hass.async_block_till_done()

    await hass.services.async_call(
        "climate",
        "set_hvac_mode",
        {"entity_id": ENTITY_ID, "hvac_mode": "heat"},
        blocking=True,
    )
    mock_pitboss.turn_grill_off.assert_not_awaited()


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_set_temperature(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data({"moduleIsOn": True, "isFahrenheit": True})
    await hass.async_block_till_done()

    await hass.services.async_call(
        "climate",
        "set_temperature",
        {"entity_id": ENTITY_ID, "temperature": 275},
        blocking=True,
    )
    # The PBV4PS2 board accepts setpoints in steps of ten, so it does not
    # accept 275. The entity rounds in the same way as pytboss. Thus we send
    # and show the value that the board will report.
    mock_pitboss.set_grill_temperature.assert_awaited_once_with(270)

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes["temperature"] == 270.0


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_the_setpoint_holds_until_the_grill_confirms_it(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    """The entity holds the requested setpoint until the grill reports it.

    The board clears its status when it sends a command to the MCU. The next
    poll still contains the old setpoint, and the slider went back to it. The
    entity must hold the requested value until the grill reports it, or until
    the settle period ends. After that, the entity shows the grill's value.
    """
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data(
        {"moduleIsOn": True, "isFahrenheit": True, "grillSetTemp": 250}
    )
    await hass.async_block_till_done()

    await hass.services.async_call(
        "climate",
        "set_temperature",
        {"entity_id": ENTITY_ID, "temperature": 300},
        blocking=True,
    )

    # A poll returns the old setpoint. The entity holds the requested one.
    coordinator.async_set_updated_data(
        {"moduleIsOn": True, "isFahrenheit": True, "grillSetTemp": 250}
    )
    await hass.async_block_till_done()
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes["temperature"] == 300.0

    # The grill reports the new setpoint. From now on, use the grill's value.
    coordinator.async_set_updated_data(
        {"moduleIsOn": True, "isFahrenheit": True, "grillSetTemp": 300}
    )
    await hass.async_block_till_done()
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes["temperature"] == 300.0

    coordinator.async_set_updated_data(
        {"moduleIsOn": True, "isFahrenheit": True, "grillSetTemp": 250}
    )
    await hass.async_block_till_done()
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes["temperature"] == 250.0


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_a_unit_change_invalidates_the_held_setpoint(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    """A request for 225 °F must not show as 225 °C.

    If the grill's unit changes during the settle period, the requested number
    is wrong in the new unit. The entity must show the grill's value
    immediately.
    """
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data(
        {"moduleIsOn": True, "isFahrenheit": True, "grillSetTemp": 250}
    )
    await hass.async_block_till_done()

    await hass.services.async_call(
        "climate",
        "set_temperature",
        {"entity_id": ENTITY_ID, "temperature": 300},
        blocking=True,
    )

    # Use 100 °C, which is exactly 212 °F. That is different from the held
    # value of 300 and from the first value of 250. Do not use 121 °C. It is
    # 249.8 °F, which rounds to 250, so the test could not detect code that
    # kept the old data.
    coordinator.async_set_updated_data(
        {"moduleIsOn": True, "isFahrenheit": False, "grillSetTemp": 100}
    )
    await hass.async_block_till_done()
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    # This is 100 °C in Fahrenheit, because the test uses imperial units. It is
    # not the old value of 300.
    assert state.attributes["temperature"] == 212.0


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_an_unconfirmed_setpoint_expires_with_the_settle_window(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    """If the grill does not accept the value, the entity stops showing it."""
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data(
        {"moduleIsOn": True, "isFahrenheit": True, "grillSetTemp": 250}
    )
    await hass.async_block_till_done()
    mock_pitboss.get_state.reset_mock()

    await hass.services.async_call(
        "climate",
        "set_temperature",
        {"entity_id": ENTITY_ID, "temperature": 300},
        blocking=True,
    )
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes["temperature"] == 300.0

    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=MCU_SETTLE_SECONDS + 1)
    )
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes["temperature"] == 250.0
    # At the end of the settle period, we also read the grill again.
    assert mock_pitboss.get_state.await_count >= 1


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_turn_off(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data({"moduleIsOn": True})
    await hass.async_block_till_done()

    await hass.services.async_call(
        "climate",
        "set_hvac_mode",
        {"entity_id": ENTITY_ID, "hvac_mode": "off"},
        blocking=True,
    )
    mock_pitboss.turn_grill_off.assert_awaited_once()
    # The setpoint is the user's setting. Do not change it when the grill goes
    # off.
    mock_pitboss.set_grill_temperature.assert_not_awaited()


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_hvac_mode(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]

    # There is no data yet, so the entity is unavailable.
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == "unavailable"

    coordinator.async_set_updated_data({"moduleIsOn": True})
    await hass.async_block_till_done()
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == HVACMode.HEAT.value

    coordinator.async_set_updated_data({"moduleIsOn": False})
    await hass.async_block_till_done()
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == HVACMode.OFF.value


@pytest.mark.parametrize(
    "data,want",
    [
        ({"hotState": True, "moduleIsOn": True}, HVACAction.HEATING),
        (
            {"hotState": False, "moduleIsOn": False, "fanState": True},
            HVACAction.COOLING,
        ),
        ({"hotState": False, "moduleIsOn": True, "fanState": True}, HVACAction.FAN),
        ({"hotState": False, "moduleIsOn": False, "fanState": False}, HVACAction.OFF),
        ({"hotState": False, "moduleIsOn": True, "fanState": False}, HVACAction.IDLE),
    ],
)
@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_hvac_action(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    data: StateDict,
    want: HVACAction,
) -> None:
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data(data)
    await hass.async_block_till_done()
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes["hvac_action"] == want.value


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_hvac_mode_and_action_none_without_data(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    await mock_add_config_entry()
    entity = get_entity(hass, "climate", ENTITY_ID, GrillClimate)
    assert entity.hvac_mode is None
    assert entity.hvac_action is None


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_bounds_come_from_the_boards_setpoints(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    """The Fahrenheit limits are the first and the last accepted setpoints."""
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data({"isFahrenheit": True})
    await hass.async_block_till_done()

    increments = coordinator.api.spec.temp_increments
    assert increments
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes["min_temp"] == min(increments)
    assert state.attributes["max_temp"] == max(increments)
    assert state.attributes["allowed_setpoints"] == [float(v) for v in increments]
    assert "smoke_mode_temps" not in state.attributes


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_celsius_setpoints_use_the_boards_own_conversion(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    """The Celsius list uses floor((F - 32) / 1.8), as the boards do."""
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data({"isFahrenheit": False})
    await hass.async_block_till_done()

    increments = coordinator.api.spec.temp_increments
    assert increments
    expected = [float(floor((v - 32) / 1.8)) for v in increments]
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes["allowed_setpoints"] == expected
    assert "smoke_mode_temps" not in state.attributes


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_celsius_setpoints_prefer_typed_celsius_temp_increments(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    """When `spec.celsius_temp_increments` is populated, use it over F->C conversion."""
    mock_pitboss.spec = replace(
        mock_pitboss.spec,
        celsius_temp_increments=[60, 70, 80],
        json={},
    )
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data({"isFahrenheit": False})
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes["allowed_setpoints"] == [60.0, 70.0, 80.0]


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_smoke_mode_temps_exposed_in_grill_unit(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    """Smoke-mode temperatures appear in extra_state_attributes when declared."""
    mock_pitboss.spec = replace(
        mock_pitboss.spec,
        smoke_mode_temps=[150, 160, 180],
        smoke_mode_temps_celsius=[],
    )
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]

    coordinator.async_set_updated_data({"isFahrenheit": True})
    await hass.async_block_till_done()
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes["smoke_mode_temps"] == [150.0, 160.0, 180.0]

    # Without a Celsius list, falls back to floor((F - 32) / 1.8) = [65.0, 71.0, 82.0].
    coordinator.async_set_updated_data({"isFahrenheit": False})
    await hass.async_block_till_done()
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes["smoke_mode_temps"] == [65.0, 71.0, 82.0]

    # When an explicit Celsius list is declared with distinct values, use it directly.
    mock_pitboss.spec = replace(
        mock_pitboss.spec,
        smoke_mode_temps=[150, 160, 180],
        smoke_mode_temps_celsius=[60, 70, 80],
    )
    coordinator.async_set_updated_data({"isFahrenheit": False})
    await hass.async_block_till_done()
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes["smoke_mode_temps"] == [60.0, 70.0, 80.0]
