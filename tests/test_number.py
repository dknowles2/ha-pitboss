from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import timedelta
from unittest.mock import Mock

import pytest
from conftest import enable_entity, get_entity
from freezegun.api import FrozenDateTimeFactory
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_system import METRIC_SYSTEM, US_CUSTOMARY_SYSTEM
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
    mock_restore_cache_with_extra_data,
)

from custom_components.pitboss.const import DOMAIN, MCU_SETTLE_SECONDS
from custom_components.pitboss.coordinator import PitBossDataUpdateCoordinator
from custom_components.pitboss.number import (
    TargetProbeTemperature,
    TemperatureAlertNumber,
)


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_an_entity_per_probe(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    """Each probe has a target, with or without a board command.

    This grill has only the `set-probe-1-temperature` command. The target for
    P2 goes to the grill's own store. The grill has two probes, so there is no
    P3 or P4.
    """
    await mock_add_config_entry()
    assert hass.states.get("number.mygrill_mpc_target") is not None
    assert hass.states.get("number.mygrill_p2_target") is not None
    assert hass.states.get("number.mygrill_p3_target") is None


@pytest.mark.parametrize("model", ["PB1150PS3"])
async def test_both_probe_entities_created(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    """This grill has no MPC port, so the names are "Probe 1", "Probe 2" and so on."""
    await mock_add_config_entry()
    assert hass.states.get("number.mygrill_probe_1_target") is not None
    assert hass.states.get("number.mygrill_probe_2_target") is not None


@pytest.mark.parametrize("model", ["PB2180LK"])
async def test_probes_without_any_command_still_get_targets(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    """A grill with four probes and no probe command has four targets.

    The targets go to the grill's own store.
    """
    await mock_add_config_entry()
    for probe_number in (1, 2, 3, 4):
        entity_id = f"number.mygrill_probe_{probe_number}_target"
        assert hass.states.get(entity_id) is not None, entity_id


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_native_value_and_availability(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]

    # The entity is available with no probe plugged in. The user can set a
    # target before the probe goes into the meat.
    coordinator.async_set_updated_data({"p1Target": 165, "isFahrenheit": True})
    await hass.async_block_till_done()
    state = hass.states.get("number.mygrill_mpc_target")
    assert state is not None
    assert state.state == "165"

    coordinator.async_set_updated_data(
        {"p1Target": 165, "p1Temp": 70, "isFahrenheit": True}
    )
    await hass.async_block_till_done()
    state = hass.states.get("number.mygrill_mpc_target")
    assert state is not None
    assert state.state == "165"
    assert state.attributes["unit_of_measurement"] == "°F"
    assert state.attributes["step"] == 1
    # This is one step above the value that means "no target". See
    # `test_the_dial_does_not_offer_the_no_target_placeholder`.
    assert state.attributes["min"] == 51
    assert state.attributes["max"] == 250


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_set_native_value(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data(
        {"p1Target": 165, "p1Temp": 70, "isFahrenheit": True}
    )
    await hass.async_block_till_done()

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": "number.mygrill_mpc_target", "value": 180},
        blocking=True,
    )
    mock_pitboss.set_probe_target.assert_awaited_once_with(1, 180)


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_native_value_none_without_data(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    await mock_add_config_entry()
    entity = get_entity(
        hass, "number", "number.mygrill_mpc_target", TargetProbeTemperature
    )
    assert entity.native_value is None


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_setting_a_target_goes_through_the_library(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    """pytboss selects how to send the target of each probe."""
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data({"moduleIsOn": True, "isFahrenheit": True})
    await hass.async_block_till_done()

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": "number.mygrill_p2_target", "value": 165},
        blocking=True,
    )

    mock_pitboss.set_probe_target.assert_awaited_once_with(2, 165)
    state = hass.states.get("number.mygrill_p2_target")
    assert state is not None
    assert state.state == "165"


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_a_target_set_while_off_is_kept(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    """The grill's store does not accept values while the grill is off."""
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    mock_pitboss.set_probe_target.side_effect = UnsupportedOperation
    coordinator.async_set_updated_data({"moduleIsOn": False, "isFahrenheit": True})
    await hass.async_block_till_done()

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": "number.mygrill_p2_target", "value": 165},
        blocking=True,
    )

    # The entity still shows the target that will go to the grill at power-on.
    state = hass.states.get("number.mygrill_p2_target")
    assert state is not None
    assert state.state == "165"
    assert coordinator.restored_targets[2] == 165


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_a_target_set_while_off_is_written_at_power_on(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    """A target that was set while the grill was off goes to it at power-on."""
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    mock_pitboss.set_probe_target.side_effect = UnsupportedOperation
    coordinator.async_set_updated_data({"moduleIsOn": False, "isFahrenheit": True})
    await coordinator.async_set_probe_target(2, 165)

    mock_pitboss.set_probe_target.side_effect = None
    mock_pitboss.get_probe_targets.return_value = {}
    await coordinator._async_refresh_probe_targets({"moduleIsOn": True})

    mock_pitboss.set_probe_target.assert_awaited_with(2, 165)


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_targets_are_seeded_only_once_per_power_cycle(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    mock_pitboss.set_probe_target.side_effect = UnsupportedOperation
    coordinator.async_set_updated_data({"moduleIsOn": False, "isFahrenheit": True})
    await coordinator.async_set_probe_target(2, 165)
    mock_pitboss.set_probe_target.side_effect = None
    mock_pitboss.set_probe_target.reset_mock()
    mock_pitboss.get_probe_targets.return_value = {}

    for _ in range(3):
        await coordinator._async_refresh_probe_targets({"moduleIsOn": True})
    assert mock_pitboss.set_probe_target.await_count == 1

    # The grill goes off and on. This clears its store, so send the target
    # again.
    await coordinator._async_refresh_probe_targets({"moduleIsOn": False})
    await coordinator._async_refresh_probe_targets({"moduleIsOn": True})
    assert mock_pitboss.set_probe_target.await_count == 2


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_a_target_the_grill_already_has_is_not_overwritten(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    """A target that was set elsewhere replaces the one that we hold."""
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    mock_pitboss.set_probe_target.side_effect = UnsupportedOperation
    coordinator.async_set_updated_data({"moduleIsOn": False, "isFahrenheit": True})
    await coordinator.async_set_probe_target(2, 165)
    mock_pitboss.set_probe_target.side_effect = None
    mock_pitboss.set_probe_target.reset_mock()
    mock_pitboss.get_probe_targets.return_value = {2: 190}

    await coordinator._async_refresh_probe_targets({"moduleIsOn": True})

    mock_pitboss.set_probe_target.assert_not_awaited()
    assert coordinator.probe_target(2) == 190


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_a_target_restored_after_a_power_cycle_still_reaches_the_grill(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    """A restored target goes to a grill that restarted while we were stopped.

    Home Assistant adds the entities after the first refresh. That refresh has
    already sent an empty set of targets. The restored target must start a
    second send, or it shows here but never goes to the grill.
    """
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    # This is the first refresh. The grill is on, and the restart cleared its
    # store.
    await coordinator._async_refresh_probe_targets({"moduleIsOn": True})
    mock_pitboss.set_probe_target.reset_mock()

    # Now the entity restores the target from before the restart.
    coordinator.note_restored_target(2, 165)
    await coordinator._async_refresh_probe_targets({"moduleIsOn": True})

    mock_pitboss.set_probe_target.assert_awaited_once_with(2, 165)


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_a_restored_target_the_grill_already_has_is_not_rewritten(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    """A restored target must not replace one that was set in the vendor's app."""
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    mock_pitboss.get_probe_targets.return_value = {2: 190}
    await coordinator._async_refresh_probe_targets({"moduleIsOn": True})
    mock_pitboss.set_probe_target.reset_mock()

    coordinator.note_restored_target(2, 165)
    await coordinator._async_refresh_probe_targets({"moduleIsOn": True})

    mock_pitboss.set_probe_target.assert_not_awaited()
    assert coordinator.probe_target(2) == 190


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_the_value_we_set_survives_a_stale_board_report(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    """The entity holds the requested target while the board reports the old one.

    `probe_target` uses `pNTarget` first, so the slider would go back to the
    old value. This is the usual case, because 15 of the 20 control boards
    report `p1Target`.
    """
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data(
        {"p1Target": 165, "p1Temp": 70, "isFahrenheit": True}
    )
    await hass.async_block_till_done()

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": "number.mygrill_mpc_target", "value": 180},
        blocking=True,
    )
    await hass.async_block_till_done()

    state = hass.states.get("number.mygrill_mpc_target")
    assert state is not None
    assert state.state == "180"

    # The board still reports the old value. The entity must not show it.
    coordinator.async_set_updated_data(
        {"p1Target": 165, "p1Temp": 70, "isFahrenheit": True}
    )
    await hass.async_block_till_done()
    state = hass.states.get("number.mygrill_mpc_target")
    assert state is not None
    assert state.state == "180"


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_the_grill_wins_once_it_confirms(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    """After the board reports the new target, the entity uses the board's value."""
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data({"p1Target": 165, "isFahrenheit": True})
    await hass.async_block_till_done()

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": "number.mygrill_mpc_target", "value": 180},
        blocking=True,
    )
    coordinator.async_set_updated_data({"p1Target": 180, "isFahrenheit": True})
    await hass.async_block_till_done()

    entity = get_entity(
        hass, "number", "number.mygrill_mpc_target", TargetProbeTemperature
    )
    assert entity._pending_value is None
    state = hass.states.get("number.mygrill_mpc_target")
    assert state is not None
    assert state.state == "180"


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_a_unit_change_invalidates_the_held_target(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    """A target that was requested in Fahrenheit is wrong after a unit change."""
    entry = await mock_add_config_entry()
    coordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data({"moduleIsOn": True, "isFahrenheit": True})
    await hass.async_block_till_done()

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": "number.mygrill_p2_target", "value": 165},
        blocking=True,
    )

    # Use 90 °C, which is 194 °F. Do not use 74 °C. It is 165.2 °F, which
    # rounds to the held value of 165, so the test could not detect the error.
    coordinator.async_set_updated_data(
        {"moduleIsOn": True, "isFahrenheit": False, "p2Target": 90}
    )
    await hass.async_block_till_done()
    state = hass.states.get("number.mygrill_p2_target")
    assert state is not None
    # This is 90 °C in Fahrenheit, because the test uses imperial units. It is
    # not the old value of 165.
    assert float(state.state) == 194.0


def _stored_target(entity_id: str, value: float, unit: str) -> tuple[State, dict]:
    """Return a probe target as `RestoreNumber` writes it at shutdown."""
    return (
        State(entity_id, str(value), {"unit_of_measurement": unit}),
        {
            "native_max_value": 250.0,
            "native_min_value": 50.0,
            "native_step": 1.0,
            "native_unit_of_measurement": unit,
            "native_value": value,
        },
    )


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_a_restored_target_is_converted_into_the_grills_unit(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    """The unit of the grill changed to Fahrenheit while we were stopped.

    The restored number has the unit that was displayed. The coordinator reads
    it in the grill's current unit. Without a conversion, a target of 71 °C
    would become 71 °F, which is below the range of the probe.
    """
    mock_restore_cache_with_extra_data(
        hass,
        [_stored_target("number.mygrill_p2_target", 71, UnitOfTemperature.CELSIUS)],
    )

    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]

    # 71 °C is 159.8 °F, and the grill accepts whole degrees only.
    assert coordinator.restored_targets[2] == 160


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_a_restored_target_already_in_the_grills_unit_is_left_alone(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    """The usual case: nothing changed during the restart."""
    mock_restore_cache_with_extra_data(
        hass,
        [_stored_target("number.mygrill_p2_target", 165, UnitOfTemperature.FAHRENHEIT)],
    )

    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]

    assert coordinator.restored_targets[2] == 165


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_the_grills_own_target_wins_over_a_restored_one(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    """A target that was set in the vendor's app replaces the restored one."""
    mock_restore_cache_with_extra_data(
        hass,
        [_stored_target("number.mygrill_p2_target", 165, UnitOfTemperature.FAHRENHEIT)],
    )
    mock_pitboss.get_probe_targets.return_value = {2: 190}
    # The grill has targets only while it is on. With the empty state from
    # `mock_add_config_entry`, the code would not read them. `side_effect` has
    # priority over the `return_value` that the fixture sets.
    mock_pitboss.get_state.side_effect = lambda: {
        "moduleIsOn": True,
        "isFahrenheit": True,
    }

    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]

    assert 2 not in coordinator.restored_targets
    assert coordinator.probe_target(2) == 190


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_a_target_the_grill_never_takes_is_dropped_after_the_window(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    """The entity shows the requested value for a limited time only.

    `native_value` holds the value so that the slider does not go back to the
    old `pNTarget`. If the grill never reports the new value, the entity must
    stop showing it, because the grill does not use it.
    """
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data(
        {"p1Target": 165, "p1Temp": 70, "isFahrenheit": True}
    )
    await hass.async_block_till_done()

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": "number.mygrill_mpc_target", "value": 180},
        blocking=True,
    )
    state = hass.states.get("number.mygrill_mpc_target")
    assert state is not None
    assert state.state == "180"

    # The grill continues to report the old target.
    mock_pitboss.get_state.reset_mock()
    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=MCU_SETTLE_SECONDS + 1)
    )
    await hass.async_block_till_done()

    state = hass.states.get("number.mygrill_mpc_target")
    assert state is not None
    assert state.state == "165"
    # At the end of the settle period, we also read the grill again.
    assert mock_pitboss.get_state.await_count >= 1


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_a_target_the_grill_takes_survives_the_window(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    """The end of the settle period does not remove a target that was accepted."""
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data(
        {"p1Target": 165, "p1Temp": 70, "isFahrenheit": True}
    )
    await hass.async_block_till_done()

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": "number.mygrill_mpc_target", "value": 180},
        blocking=True,
    )
    mock_pitboss.get_state.side_effect = lambda: {
        "p1Target": 180,
        "p1Temp": 70,
        "isFahrenheit": True,
    }

    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=MCU_SETTLE_SECONDS + 1)
    )
    await hass.async_block_till_done()

    state = hass.states.get("number.mygrill_mpc_target")
    assert state is not None
    assert state.state == "180"


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_a_second_set_replaces_the_window_rather_than_queueing(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    """The second set starts a new settle period.

    There is some time between the two sets. If the first timer stayed active,
    it would end during the second settle period, and remove a target that the
    grill can still report.
    """
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data(
        {"p1Target": 165, "p1Temp": 70, "isFahrenheit": True}
    )
    await hass.async_block_till_done()

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": "number.mygrill_mpc_target", "value": 180},
        blocking=True,
    )

    # Go near the end of the first settle period, but not past it.
    freezer.tick(timedelta(seconds=MCU_SETTLE_SECONDS - 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": "number.mygrill_mpc_target", "value": 200},
        blocking=True,
    )

    entity = get_entity(
        hass, "number", "number.mygrill_mpc_target", TargetProbeTemperature
    )
    assert entity._pending_value == 200

    # Go past the end of the first settle period, but stay in the second.
    freezer.tick(timedelta(seconds=2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get("number.mygrill_mpc_target")
    assert state is not None
    assert state.state == "200"

    # The second settle period ends, and the entity shows the grill's value.
    freezer.tick(timedelta(seconds=MCU_SETTLE_SECONDS))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert entity._cancel_settle is None
    state = hass.states.get("number.mygrill_mpc_target")
    assert state is not None
    assert state.state == "165"


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_chamber_setpoint_ships_disabled(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    """The climate entity controls the same setting, so this one is disabled."""
    await mock_add_config_entry()
    assert hass.states.get("number.mygrill_chamber_setpoint") is None
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id(
        "number", DOMAIN, "chamber_setpoint_mygrillid"
    )
    assert entity_id is not None
    entry = registry.async_get(entity_id)
    assert entry is not None
    assert entry.disabled_by is not None


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_chamber_setpoint_snaps_to_what_the_board_honours(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    entry = await mock_add_config_entry()
    entity_id = await enable_entity(hass, entry, "number", "chamber_setpoint_mygrillid")
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data({"isFahrenheit": True, "grillSetTemp": 250})
    await hass.async_block_till_done()
    mock_pitboss.set_grill_temperature.reset_mock()

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": entity_id, "value": 275},
        blocking=True,
    )

    # The PBV4PS2 board accepts setpoints in steps of ten, so it does not
    # accept 275.
    mock_pitboss.set_grill_temperature.assert_awaited_once_with(270)
    state = hass.states.get(entity_id)
    assert state is not None
    assert float(state.state) == 270.0


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_chamber_setpoint_bounds_come_from_the_boards_setpoints(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    """The limits are the same as those of the climate entity."""
    entry = await mock_add_config_entry()
    entity_id = await enable_entity(hass, entry, "number", "chamber_setpoint_mygrillid")
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data({"isFahrenheit": True})
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes["min"] == 130
    assert state.attributes["max"] == 420
    climate = hass.states.get("climate.mygrill_grill_temperature")
    assert climate is not None
    assert state.attributes["min"] == climate.attributes["min_temp"]
    assert state.attributes["max"] == climate.attributes["max_temp"]


@pytest.mark.parametrize("model", ["PBV4PS2"])
@pytest.mark.parametrize(
    "units,want_step", [(US_CUSTOMARY_SYSTEM, 5.0), (METRIC_SYSTEM, 1.0)]
)
async def test_chamber_setpoint_steps_in_the_unit_it_is_shown_in(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    want_step: float,
) -> None:
    """The step agrees with the unit that Home Assistant displays.

    `NumberEntity` converts the limits but not the step. A step of five
    Fahrenheit degrees could become five Celsius degrees. The test uses the
    same Fahrenheit grill for the two cases, and changes only the displayed
    unit.
    """
    entry = await mock_add_config_entry()
    entity_id = await enable_entity(hass, entry, "number", "chamber_setpoint_mygrillid")
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data({"isFahrenheit": True})
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes["step"] == want_step


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_the_two_setpoint_controls_never_disagree(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    """A change to one setpoint control shows immediately in the other.

    This is why the coordinator holds the requested setpoint. If each entity
    held its own value, the other would show the old setpoint until the settle
    period ends, because the grill has not reported the new one.
    """
    entry = await mock_add_config_entry()
    entity_id = await enable_entity(hass, entry, "number", "chamber_setpoint_mygrillid")
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data(
        {"moduleIsOn": True, "isFahrenheit": True, "grillSetTemp": 250}
    )
    await hass.async_block_till_done()

    # Set the value on the climate entity. The number changes immediately.
    await hass.services.async_call(
        "climate",
        "set_temperature",
        {"entity_id": "climate.mygrill_grill_temperature", "temperature": 300},
        blocking=True,
    )
    state = hass.states.get(entity_id)
    assert state is not None
    assert float(state.state) == 300.0

    # Now set the value on the number.
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": entity_id, "value": 200},
        blocking=True,
    )
    climate = hass.states.get("climate.mygrill_grill_temperature")
    assert climate is not None
    assert climate.attributes["temperature"] == 200.0


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_the_settle_timer_does_not_outlive_the_entry(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    """An unload cancels the `async_call_later` timer.

    The test checks the timer itself. A late callback would do no harm, because
    the base coordinator does not refresh after a shutdown.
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
        {"entity_id": "climate.mygrill_grill_temperature", "temperature": 300},
        blocking=True,
    )
    assert coordinator._cancel_setpoint_settle is not None

    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    assert coordinator._cancel_setpoint_settle is None


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_the_dial_does_not_offer_the_no_target_placeholder(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    """The user can keep the minimum value as a target.

    `probe_target` ignores the value that means "no target". If the slider
    offered that value, the entity would hold it for the settle period and then
    become unknown.
    """
    entry = await mock_add_config_entry()
    coordinator = hass.data[DOMAIN][entry.entry_id]
    mock_pitboss.is_connected.return_value = True
    coordinator.async_set_updated_data({"isFahrenheit": True, "moduleIsOn": True})

    state = hass.states.get("number.mygrill_mpc_target")
    assert state is not None
    minimum = state.attributes["min"]
    assert minimum > coordinator.probe_target_floor

    # The minimum that the entity offers stays set.
    coordinator.probe_targets[1] = int(minimum)
    assert coordinator.probe_target(1) == int(minimum)


def _enable_fan_speed(
    mock_pitboss: Mock,
    *,
    min_speed: int | None = 20,
    max_speed: int | None = 100,
    step: int | None = 1,
) -> None:
    orig_spec = mock_pitboss.spec
    commands = {
        **orig_spec.control_board.commands,
        "set-fan-speed": Command(slug="set-fan-speed", _hex="FE00", _js_func=None),
    }
    mock_pitboss.spec = replace(
        orig_spec,
        control_board=replace(orig_spec.control_board, commands=commands),
        fan_mode_min_speed=min_speed,
        fan_mode_max_speed=max_speed,
        fan_mode_speed_step=step,
    )


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_fan_speed_not_created_without_command(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    """Grills without `set-fan-speed` do not get a fan speed entity."""
    await mock_add_config_entry()
    assert hass.states.get("number.mygrill_fan_speed") is None


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_fan_speed_set_update_and_rounding(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    """Fan speed uses spec bounds, rounds floats, updates consecutively, and survives coordinator updates."""
    _enable_fan_speed(mock_pitboss, min_speed=20, max_speed=100, step=5)

    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data({"isFahrenheit": True, "moduleIsOn": True})
    await hass.async_block_till_done()

    state = hass.states.get("number.mygrill_fan_speed")
    assert state is not None
    assert state.attributes["unit_of_measurement"] == "%"
    assert state.attributes["min"] == 20
    assert state.attributes["max"] == 100
    assert state.attributes["step"] == 5

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": "number.mygrill_fan_speed", "value": 65.6},
        blocking=True,
    )
    mock_pitboss.set_fan_speed.assert_awaited_once_with(66)
    state = hass.states.get("number.mygrill_fan_speed")
    assert state is not None
    assert state.state == "66"

    # Coordinator updates preserve the remembered speed.
    coordinator.async_set_updated_data(
        {"isFahrenheit": True, "moduleIsOn": True, "grillTemp": 250}
    )
    await hass.async_block_till_done()
    state = hass.states.get("number.mygrill_fan_speed")
    assert state is not None
    assert state.state == "66"

    # Setting a second speed updates cached native_value.
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": "number.mygrill_fan_speed", "value": 80},
        blocking=True,
    )
    assert mock_pitboss.set_fan_speed.await_args_list[-1].args == (80,)
    state = hass.states.get("number.mygrill_fan_speed")
    assert state is not None
    assert state.state == "80"


@pytest.mark.parametrize("model", ["PBV4PS2"])
@pytest.mark.parametrize(
    ("min_speed", "max_speed", "step", "expected"),
    [
        (80, 20, 1, (0, 100, 1)),
        (120, 150, 1, (0, 100, 1)),
        (-20, -5, 1, (0, 100, 1)),
        (105, None, -3, (0, 100, 1)),
        (None, -5, None, (0, 100, 1)),
        (20, 100, 500, (20, 100, 1)),
        (None, None, 0, (0, 100, 1)),
    ],
)
async def test_fan_speed_handles_invalid_bounds(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
    min_speed: int | None,
    max_speed: int | None,
    step: int | None,
    expected: tuple[int, int, int],
) -> None:
    """Out-of-range, inverted, or oversized fan_mode_* metadata falls back safely."""
    _enable_fan_speed(mock_pitboss, min_speed=min_speed, max_speed=max_speed, step=step)

    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data({"isFahrenheit": True, "moduleIsOn": True})
    await hass.async_block_till_done()

    state = hass.states.get("number.mygrill_fan_speed")
    assert state is not None
    assert (
        state.attributes["min"],
        state.attributes["max"],
        state.attributes["step"],
    ) == expected


@pytest.mark.parametrize("model", ["PBV4PS2"])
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
async def test_fan_speed_wraps_errors_and_preserves_prior_state(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
    raised: Exception,
) -> None:
    """Failed commands raise HomeAssistantError and keep the prior value intact."""
    _enable_fan_speed(mock_pitboss)

    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data({"isFahrenheit": True, "moduleIsOn": True})
    await hass.async_block_till_done()

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": "number.mygrill_fan_speed", "value": 50},
        blocking=True,
    )
    mock_pitboss.set_fan_speed.side_effect = raised

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "number",
            "set_value",
            {"entity_id": "number.mygrill_fan_speed", "value": 75},
            blocking=True,
        )
    state = hass.states.get("number.mygrill_fan_speed")
    assert state is not None
    assert state.state == "50"


@pytest.mark.parametrize("model", ["PBV4PS2"])
@pytest.mark.parametrize(
    ("cached_value", "expected_state"),
    [
        (45, "45"),
        (15, "unknown"),
        (120, "unknown"),
        (None, "unknown"),
    ],
)
async def test_fan_speed_restore_validation(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
    cached_value: float | None,
    expected_state: str,
) -> None:
    """Restore accepts in-range values and ignores out-of-range or None values."""
    _enable_fan_speed(mock_pitboss, min_speed=20, max_speed=100, step=1)
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State("number.mygrill_fan_speed", str(cached_value)),
                {
                    "native_min_value": 20.0,
                    "native_max_value": 100.0,
                    "native_step": 1.0,
                    "native_unit_of_measurement": "%",
                    "native_value": cached_value,
                },
            )
        ],
    )

    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data({"isFahrenheit": True, "moduleIsOn": True})
    await hass.async_block_till_done()

    state = hass.states.get("number.mygrill_fan_speed")
    assert state is not None
    assert state.state == expected_state


def _enable_temp_alerts(
    mock_pitboss: Mock,
    commands_to_add: tuple[str, ...] = ("set-high-temp-alert", "set-low-temp-alert"),
) -> None:
    orig_spec = mock_pitboss.spec
    commands = dict(orig_spec.control_board.commands)
    for slug in commands_to_add:
        commands[slug] = Command(slug=slug, _hex="FE00", _js_func=None)
    mock_pitboss.spec = replace(
        orig_spec,
        control_board=replace(orig_spec.control_board, commands=commands),
    )


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_temp_alerts_not_created_without_commands(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    await mock_add_config_entry()
    assert hass.states.get("number.mygrill_high_temperature_alert") is None
    assert hass.states.get("number.mygrill_low_temperature_alert") is None


@pytest.mark.parametrize("model", ["PBV4PS2"])
@pytest.mark.parametrize(
    ("commands_to_add", "expect_high", "expect_low"),
    [
        (("set-high-temp-alert",), True, False),
        (("set-low-temp-alert",), False, True),
    ],
)
async def test_temp_alerts_created_independently(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
    commands_to_add: tuple[str, ...],
    expect_high: bool,
    expect_low: bool,
) -> None:
    _enable_temp_alerts(mock_pitboss, commands_to_add)
    await mock_add_config_entry()
    assert (
        hass.states.get("number.mygrill_high_temperature_alert") is not None
    ) is expect_high
    assert (
        hass.states.get("number.mygrill_low_temperature_alert") is not None
    ) is expect_low


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_temp_alerts_set_unit_flip_and_clamping(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    hass.config.units = US_CUSTOMARY_SYSTEM
    _enable_temp_alerts(mock_pitboss)
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data({"isFahrenheit": True, "moduleIsOn": True})
    await hass.async_block_till_done()

    # Overheat alert above max cook setpoint (420 °F on PBV4PS2) is allowed.
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": "number.mygrill_high_temperature_alert", "value": 500.6},
        blocking=True,
    )
    mock_pitboss.set_high_temp_alert.assert_awaited_once_with(501)
    high = hass.states.get("number.mygrill_high_temperature_alert")
    assert high is not None
    assert high.state == "501"
    assert high.attributes["unit_of_measurement"] == "°F"

    # 0 °F is valid and must clamp to 0 °C (not -18 °C) when panel flips to °C.
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": "number.mygrill_low_temperature_alert", "value": 0},
        blocking=True,
    )
    mock_pitboss.set_low_temp_alert.assert_awaited_once_with(0)

    # Flip grill panel to Celsius while HA stays US Customary (mismatched units).
    coordinator.async_set_updated_data({"isFahrenheit": False, "moduleIsOn": True})
    await hass.async_block_till_done()
    high_mismatch = hass.states.get("number.mygrill_high_temperature_alert")
    assert high_mismatch is not None
    assert high_mismatch.attributes["unit_of_measurement"] == "°F"
    # 501 °F -> 261 °C native -> 501.8 °F displayed by HA in °F.
    assert float(high_mismatch.state) == pytest.approx(501.8, abs=0.2)

    # Extra restore data preserves the original Fahrenheit threshold & unit even
    # while the grill panel is transiently flipped to Celsius.
    high_entity = get_entity(
        hass,
        "number",
        "number.mygrill_high_temperature_alert",
        TemperatureAlertNumber,
    )
    low_entity = get_entity(
        hass,
        "number",
        "number.mygrill_low_temperature_alert",
        TemperatureAlertNumber,
    )
    assert high_entity.extra_restore_state_data.as_dict()["native_value"] == 501
    assert (
        high_entity.extra_restore_state_data.as_dict()["native_unit_of_measurement"]
        == UnitOfTemperature.FAHRENHEIT
    )
    assert low_entity.extra_restore_state_data.as_dict()["native_value"] == 0
    assert (
        low_entity.extra_restore_state_data.as_dict()["native_unit_of_measurement"]
        == UnitOfTemperature.FAHRENHEIT
    )

    # Now switch HA to Metric to inspect native °C directly.
    hass.config.units = METRIC_SYSTEM
    coordinator.async_set_updated_data({"isFahrenheit": False, "moduleIsOn": True})
    await hass.async_block_till_done()
    high = hass.states.get("number.mygrill_high_temperature_alert")
    low = hass.states.get("number.mygrill_low_temperature_alert")
    assert high is not None
    assert high.state == "261"
    assert high.attributes["unit_of_measurement"] == "°C"
    assert low is not None
    assert low.state == "0"

    # Mismatched Metric HA + Fahrenheit grill: bounds convert to °C and state
    # displays in °C while keeping the exact °F value internally.
    coordinator.async_set_updated_data({"isFahrenheit": True, "moduleIsOn": True})
    await hass.async_block_till_done()
    high_c_ha = hass.states.get("number.mygrill_high_temperature_alert")
    assert high_c_ha is not None
    assert high_c_ha.attributes["unit_of_measurement"] == "°C"
    assert high_c_ha.attributes["min"] == pytest.approx(-17.8, abs=0.1)
    assert high_c_ha.attributes["max"] == pytest.approx(343.3, abs=0.2)

    # Flipping HA back to US Customary recovers the exact original value without F->C->F drift.
    hass.config.units = US_CUSTOMARY_SYSTEM
    coordinator.async_set_updated_data({"isFahrenheit": True, "moduleIsOn": True})
    await hass.async_block_till_done()
    high = hass.states.get("number.mygrill_high_temperature_alert")
    assert high is not None
    assert high.state == "501"


@pytest.mark.parametrize("model", ["PBV4PS2"])
@pytest.mark.parametrize(
    ("entity_id", "api_method"),
    [
        ("number.mygrill_high_temperature_alert", "set_high_temp_alert"),
        ("number.mygrill_low_temperature_alert", "set_low_temp_alert"),
    ],
)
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
async def test_temp_alerts_wrap_errors_and_preserve_prior_state(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
    entity_id: str,
    api_method: str,
    raised: Exception,
) -> None:
    hass.config.units = US_CUSTOMARY_SYSTEM
    _enable_temp_alerts(mock_pitboss)
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data({"isFahrenheit": True, "moduleIsOn": True})
    await hass.async_block_till_done()

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": entity_id, "value": 300},
        blocking=True,
    )
    getattr(mock_pitboss, api_method).side_effect = raised

    with pytest.raises(HomeAssistantError, match="Could not set ") as exc_info:
        await hass.services.async_call(
            "number",
            "set_value",
            {"entity_id": entity_id, "value": 350},
            blocking=True,
        )
    assert exc_info.value.__cause__ is raised
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "300"


@pytest.mark.parametrize("model", ["PBV4PS2"])
@pytest.mark.parametrize(
    ("stored_value", "stored_unit", "grill_is_f", "ha_units", "expected_state"),
    [
        # Offline restart with stored °C, then grill comes online in °C: exact, no drift.
        (177.0, UnitOfTemperature.CELSIUS, False, METRIC_SYSTEM, "177"),
        # Stored °C restored onto a °F grill converts cleanly.
        (100.0, UnitOfTemperature.CELSIUS, True, US_CUSTOMARY_SYSTEM, "212"),
        # Stored 0 °F restored onto a °C grill clamps to 0 °C.
        (0.0, UnitOfTemperature.FAHRENHEIT, False, METRIC_SYSTEM, "0"),
        # Stored max 650 °F restored onto a °C grill stays within °C max.
        (650.0, UnitOfTemperature.FAHRENHEIT, False, METRIC_SYSTEM, "343"),
        # Invalid/missing unit or out-of-range/non-finite value is ignored.
        (100.0, None, True, US_CUSTOMARY_SYSTEM, "unknown"),
        (100.0, "bogus", True, US_CUSTOMARY_SYSTEM, "unknown"),
        (300.0, UnitOfTemperature.KELVIN, True, US_CUSTOMARY_SYSTEM, "unknown"),
        (-5.0, UnitOfTemperature.FAHRENHEIT, True, US_CUSTOMARY_SYSTEM, "unknown"),
        (999.0, UnitOfTemperature.FAHRENHEIT, True, US_CUSTOMARY_SYSTEM, "unknown"),
        (
            float("nan"),
            UnitOfTemperature.FAHRENHEIT,
            True,
            US_CUSTOMARY_SYSTEM,
            "unknown",
        ),
        (None, UnitOfTemperature.FAHRENHEIT, True, US_CUSTOMARY_SYSTEM, "unknown"),
    ],
)
async def test_temp_alerts_restore_validation(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
    stored_value: float | None,
    stored_unit: str | None,
    grill_is_f: bool,
    ha_units,
    expected_state: str,
) -> None:
    _enable_temp_alerts(mock_pitboss)
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State("number.mygrill_low_temperature_alert", "unavailable"),
                {
                    "native_min_value": 0.0,
                    "native_max_value": 650.0,
                    "native_step": 1.0,
                    "native_unit_of_measurement": stored_unit,
                    "native_value": stored_value,
                },
            )
        ],
    )

    entry = await mock_add_config_entry()
    hass.config.units = ha_units
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data({"isFahrenheit": grill_is_f, "moduleIsOn": True})
    await hass.async_block_till_done()

    state = hass.states.get("number.mygrill_low_temperature_alert")
    assert state is not None
    assert state.state == expected_state
