import json
import pathlib
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import timedelta
from unittest.mock import Mock

import pytest
from conftest import get_entity
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
from pytboss.api import GriddleSetTemp
from pytboss.exceptions import (
    NotConnectedError,
    RPCError,
    Unauthorized,
    UnsupportedOperation,
)
from pytboss.grills import Command
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    mock_restore_cache,
    mock_restore_cache_with_extra_data,
)

from custom_components.pitboss.const import DOMAIN
from custom_components.pitboss.select import (
    GRIDDLE_LEVELS,
    MCU_SETTLE_SECONDS,
    GriddleHeatLevelSelect,
    GrillTemperatureUnitSelect,
)

pytestmark = pytest.mark.parametrize("model", ["PBV4PS2"])


async def test_reports_the_unit_the_grill_is_in(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    entry = await mock_add_config_entry()
    coordinator = hass.data[DOMAIN][entry.entry_id]

    coordinator.async_set_updated_data({"isFahrenheit": True})
    await hass.async_block_till_done()
    state = hass.states.get("select.mygrill_grill_temperature_unit")
    assert state is not None
    assert state.state == "°F"

    coordinator.async_set_updated_data({"isFahrenheit": False})
    await hass.async_block_till_done()
    state = hass.states.get("select.mygrill_grill_temperature_unit")
    assert state is not None
    assert state.state == "°C"

    # A state that contains only a status frame has no flag. The entity then
    # uses Fahrenheit, which is also the default when we send commands.
    coordinator.async_set_updated_data({"moduleIsOn": True})
    await hass.async_block_till_done()
    state = hass.states.get("select.mygrill_grill_temperature_unit")
    assert state is not None
    assert state.state == "°F"


async def test_selecting_switches_the_grill(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    entry = await mock_add_config_entry()
    coordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data({"isFahrenheit": True})
    await hass.async_block_till_done()

    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": "select.mygrill_grill_temperature_unit", "option": "°C"},
        blocking=True,
    )

    mock_pitboss.set_temperature_unit.assert_awaited_once_with(fahrenheit=False)


async def test_the_choice_holds_until_the_grill_confirms(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    """The entity holds the requested unit until the grill confirms it.

    The board clears its stored status when it sends a command. The next poll
    still contains the old unit, and the selection would appear to go back.
    """
    entry = await mock_add_config_entry()
    coordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data({"isFahrenheit": True})
    await hass.async_block_till_done()

    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": "select.mygrill_grill_temperature_unit", "option": "°C"},
        blocking=True,
    )
    state = hass.states.get("select.mygrill_grill_temperature_unit")
    assert state is not None
    assert state.state == "°C"

    # A poll that still reports the old unit must not change the selection.
    coordinator.async_set_updated_data({"isFahrenheit": True})
    await hass.async_block_till_done()
    state = hass.states.get("select.mygrill_grill_temperature_unit")
    assert state is not None
    assert state.state == "°C"

    # After the grill confirms the unit, the entity shows the grill's value
    # again.
    coordinator.async_set_updated_data({"isFahrenheit": False})
    await hass.async_block_till_done()
    coordinator.async_set_updated_data({"isFahrenheit": True})
    await hass.async_block_till_done()
    state = hass.states.get("select.mygrill_grill_temperature_unit")
    assert state is not None
    assert state.state == "°F"


async def test_a_refresh_is_requested_after_the_mcu_settles(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    entry = await mock_add_config_entry()
    coordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data({"isFahrenheit": True})
    await hass.async_block_till_done()
    mock_pitboss.get_state.reset_mock()

    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": "select.mygrill_grill_temperature_unit", "option": "°C"},
        blocking=True,
    )
    assert mock_pitboss.get_state.await_count == 0

    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=MCU_SETTLE_SECONDS + 1)
    )
    await hass.async_block_till_done()
    assert mock_pitboss.get_state.await_count >= 1


async def test_the_choice_is_dropped_if_the_grill_never_takes_it(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    """The entity shows the requested unit for one settle period only.

    The grill can accept a command but not apply it. Without this limit, the
    entity would always show a unit that the grill does not use.
    """
    entry = await mock_add_config_entry()
    coordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data({"isFahrenheit": True})
    await hass.async_block_till_done()

    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": "select.mygrill_grill_temperature_unit", "option": "°C"},
        blocking=True,
    )
    state = hass.states.get("select.mygrill_grill_temperature_unit")
    assert state is not None
    assert state.state == "°C"

    # The grill still reports the old unit after the settle period.
    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=MCU_SETTLE_SECONDS + 1)
    )
    await hass.async_block_till_done()
    coordinator.async_set_updated_data({"isFahrenheit": True})
    await hass.async_block_till_done()

    state = hass.states.get("select.mygrill_grill_temperature_unit")
    assert state is not None
    assert state.state == "°F"


async def test_selections_do_not_pile_up_timers(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    """Each selection replaces the settle timer, and does not add one.

    `async_on_remove` only adds to a list. If each selection added a callback,
    the list would grow for as long as the entity exists, and each timer would
    run.
    """
    entry = await mock_add_config_entry()
    coordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data({"isFahrenheit": True})
    await hass.async_block_till_done()
    entity = get_entity(
        hass,
        "select",
        "select.mygrill_grill_temperature_unit",
        GrillTemperatureUnitSelect,
    )
    removals = len(entity._on_remove or ())
    confirms = []
    original = entity._async_confirm

    async def counting_confirm(now):
        confirms.append(now)
        await original(now)

    entity._async_confirm = counting_confirm  # type: ignore[method-assign]

    for option in ("°C", "°F", "°C"):
        await hass.services.async_call(
            "select",
            "select_option",
            {"entity_id": "select.mygrill_grill_temperature_unit", "option": option},
            blocking=True,
        )

    assert len(entity._on_remove or ()) == removals

    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=MCU_SETTLE_SECONDS + 1)
    )
    await hass.async_block_till_done()

    assert len(confirms) == 1


def _enable_griddle_temp(mock_pitboss: Mock) -> None:
    orig_spec = mock_pitboss.spec
    commands = {
        **orig_spec.control_board.commands,
        "set-griddle-temp": Command(
            slug="set-griddle-temp", _hex="FE00", _js_func=None
        ),
    }
    mock_pitboss.spec = replace(
        orig_spec,
        control_board=replace(orig_spec.control_board, commands=commands),
    )


async def test_griddle_heat_level_not_created_without_command(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    await mock_add_config_entry()
    assert hass.states.get("select.mygrill_griddle_heat_level") is None


async def test_griddle_heat_level_select_options_and_updates(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    _enable_griddle_temp(mock_pitboss)
    entry = await mock_add_config_entry()
    coordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data({"isFahrenheit": True, "moduleIsOn": True})
    await hass.async_block_till_done()

    state = hass.states.get("select.mygrill_griddle_heat_level")
    assert state is not None
    assert state.attributes["options"] == ["low", "medium", "high"]
    assert state.state == "unknown"

    for option, expected_enum in (
        ("low", GriddleSetTemp.LOW),
        ("medium", GriddleSetTemp.MEDIUM),
        ("high", GriddleSetTemp.HIGH),
    ):
        await hass.services.async_call(
            "select",
            "select_option",
            {"entity_id": "select.mygrill_griddle_heat_level", "option": option},
            blocking=True,
        )
        assert mock_pitboss.set_griddle_temperature.await_args_list[-1].args == (
            expected_enum,
        )
        state = hass.states.get("select.mygrill_griddle_heat_level")
        assert state is not None
        assert state.state == option

    # Coordinator updates preserve the remembered level.
    coordinator.async_set_updated_data(
        {"isFahrenheit": True, "moduleIsOn": True, "grillTemp": 350}
    )
    await hass.async_block_till_done()
    state = hass.states.get("select.mygrill_griddle_heat_level")
    assert state is not None
    assert state.state == "high"


@pytest.mark.parametrize(
    "raised",
    [
        UnsupportedOperation(),
        RPCError("failed", 500),
        Unauthorized("nope", 401),
        NotConnectedError("offline"),
        TimeoutError(),
    ],
)
async def test_griddle_heat_level_wraps_errors_and_preserves_state(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
    raised: Exception,
) -> None:
    _enable_griddle_temp(mock_pitboss)
    entry = await mock_add_config_entry()
    coordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data({"isFahrenheit": True, "moduleIsOn": True})
    await hass.async_block_till_done()

    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": "select.mygrill_griddle_heat_level", "option": "medium"},
        blocking=True,
    )
    mock_pitboss.set_griddle_temperature.side_effect = raised

    with pytest.raises(
        HomeAssistantError, match="Could not set griddle heat level"
    ) as exc_info:
        await hass.services.async_call(
            "select",
            "select_option",
            {"entity_id": "select.mygrill_griddle_heat_level", "option": "high"},
            blocking=True,
        )
    assert exc_info.value.__cause__ is raised
    state = hass.states.get("select.mygrill_griddle_heat_level")
    assert state is not None
    assert state.state == "medium"


@pytest.mark.parametrize(
    ("cached", "expected"),
    [
        ("medium", "medium"),
        ("unavailable", "unknown"),
        ("unknown", "unknown"),
        ("invalid", "unknown"),
    ],
)
async def test_griddle_heat_level_restores_valid_state(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
    cached: str,
    expected: str,
) -> None:
    _enable_griddle_temp(mock_pitboss)
    mock_restore_cache(hass, [State("select.mygrill_griddle_heat_level", cached)])

    entry = await mock_add_config_entry()
    coordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data({"isFahrenheit": True, "moduleIsOn": True})
    await hass.async_block_till_done()

    state = hass.states.get("select.mygrill_griddle_heat_level")
    assert state is not None
    assert state.state == expected


async def test_griddle_heat_level_restores_from_extra_data_when_offline(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    """Extra restore data preserves the selected level across an offline restart."""
    _enable_griddle_temp(mock_pitboss)
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State("select.mygrill_griddle_heat_level", "unavailable"),
                {"current_option": "high"},
            )
        ],
    )

    entry = await mock_add_config_entry()
    coordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data({"isFahrenheit": True, "moduleIsOn": True})
    await hass.async_block_till_done()

    state = hass.states.get("select.mygrill_griddle_heat_level")
    assert state is not None
    assert state.state == "high"
    entity = get_entity(
        hass,
        "select",
        "select.mygrill_griddle_heat_level",
        GriddleHeatLevelSelect,
    )
    extra = entity.extra_restore_state_data
    assert extra is not None
    assert extra.as_dict() == {"current_option": "high"}


@pytest.mark.parametrize("lang", ["en", "pt"])
def test_griddle_heat_level_translations_match_options(lang: str, model: str) -> None:
    del model
    path = (
        pathlib.Path(__file__).parent.parent
        / "custom_components"
        / "pitboss"
        / "translations"
        / f"{lang}.json"
    )
    translations = json.loads(path.read_text())
    states = translations["entity"]["select"]["griddle_heat_level"]["state"]
    assert set(states) == set(GRIDDLE_LEVELS)
