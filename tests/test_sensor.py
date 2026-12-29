from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import timedelta
from typing import cast
from unittest.mock import Mock

import pytest
from conftest import enable_entity, get_entity
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_system import METRIC_SYSTEM
from pytboss.grills import StateDict
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.pitboss.const import (
    DOMAIN,
    STANDBY_SCAN_INTERVAL,
    SYS_INFO_INTERVAL,
)
from custom_components.pitboss.coordinator import PitBossDataUpdateCoordinator
from custom_components.pitboss.sensor import ProbeSensor


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_probe_sensors_enabled_by_meat_probes(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    # PBV4PS2 has 2 meat probes. The sensors for probes 1 and 2 are enabled by
    # default. Those for probes 3 and 4 are in the registry but are disabled.
    await mock_add_config_entry()
    registry = er.async_get(hass)
    assert hass.states.get("sensor.mygrill_mpc") is not None
    assert hass.states.get("sensor.mygrill_p2") is not None
    assert hass.states.get("sensor.mygrill_p3") is None
    assert hass.states.get("sensor.mygrill_p4") is None
    entity_id = registry.async_get_entity_id("sensor", DOMAIN, "probe3_mygrillid")
    assert entity_id is not None
    entry = registry.async_get(entity_id)
    assert entry is not None
    assert entry.disabled_by is not None


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_recipe_sensors_created_when_supported(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    await mock_add_config_entry()
    assert hass.states.get("sensor.mygrill_recipe_time") is not None
    assert hass.states.get("sensor.mygrill_recipe_step") is not None


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_recipe_time_records_no_statistics(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    """The recipe sensors have no state class, because statistics have no use here."""
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data(
        cast(StateDict, {"moduleIsOn": True, "recipeTime": 90})
    )
    await hass.async_block_till_done()
    state = hass.states.get("sensor.mygrill_recipe_time")
    assert state is not None
    assert state.state == "90"
    assert "state_class" not in state.attributes

    # The step number also has no state class.
    coordinator.async_set_updated_data(
        cast(StateDict, {"moduleIsOn": True, "recipeStep": 2})
    )
    await hass.async_block_till_done()
    state = hass.states.get("sensor.mygrill_recipe_step")
    assert state is not None
    assert "state_class" not in state.attributes


@pytest.mark.parametrize("model", ["PB2180LK"])
async def test_recipe_sensors_absent_when_unsupported(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    await mock_add_config_entry()
    # Also check for a sensor that PB2180LK has. If we only checked that
    # sensors are absent, the test would pass when the platform is not set up,
    # or when an entity ID changes.
    assert hass.states.get("sensor.mygrill_probe_1") is not None
    assert hass.states.get("sensor.mygrill_recipe_time") is None
    assert hass.states.get("sensor.mygrill_recipe_step") is None


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_probe_native_value_and_unit(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    # The default unit system of the test is US customary. Home Assistant
    # converts the Celsius value to Fahrenheit.
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data({"p1Temp": 165, "isFahrenheit": True})
    await hass.async_block_till_done()
    state = hass.states.get("sensor.mygrill_mpc")
    assert state is not None
    assert state.state == "165"
    assert state.attributes["unit_of_measurement"] == "°F"

    coordinator.async_set_updated_data({"p1Temp": 74, "isFahrenheit": False})
    await hass.async_block_till_done()
    state = hass.states.get("sensor.mygrill_mpc")
    assert state is not None
    assert state.state == "165.2"
    assert state.attributes["unit_of_measurement"] == "°F"


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_probe_absent_unit_flag_reads_as_fahrenheit(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    """The unit is Fahrenheit when the state has no isFahrenheit flag.

    If the unit were Celsius, Home Assistant would convert 165 to 329 °F while
    the state contains only a status frame.
    """
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data({"p1Temp": 165})
    await hass.async_block_till_done()

    state = hass.states.get("sensor.mygrill_mpc")
    assert state is not None
    assert state.state == "165"
    assert state.attributes["unit_of_measurement"] == "\u00b0F"


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_recipe_sensor_availability(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    # recipeStep is an int, although StateDict in pytboss declares it as a
    # bool.
    coordinator.async_set_updated_data(
        cast(StateDict, {"moduleIsOn": False, "recipeStep": 2})
    )
    await hass.async_block_till_done()
    state = hass.states.get("sensor.mygrill_recipe_step")
    assert state is not None
    assert state.state == "unavailable"

    coordinator.async_set_updated_data(
        cast(StateDict, {"moduleIsOn": True, "recipeStep": 2})
    )
    await hass.async_block_till_done()
    state = hass.states.get("sensor.mygrill_recipe_step")
    assert state is not None
    assert state.state == "2"

    # A frame without moduleIsOn means off. The power switch uses the same
    # default.
    coordinator.async_set_updated_data(cast(StateDict, {"recipeStep": 2}))
    await hass.async_block_till_done()
    state = hass.states.get("sensor.mygrill_recipe_step")
    assert state is not None
    assert state.state == "unavailable"


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_native_value_none_without_data(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    await mock_add_config_entry()
    entity = get_entity(hass, "sensor", "sensor.mygrill_mpc", ProbeSensor)
    assert entity.native_value is None


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_firmware_version_sensor(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    """Setup reads the version one time, and the device page also shows it."""
    mock_pitboss.get_firmware_version.return_value = {"firmwareVersion": "0.5.7"}
    entry = await mock_add_config_entry()

    state = hass.states.get("sensor.mygrill_firmware_version")
    assert state is not None
    assert state.state == "0.5.7"

    device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, "mygrill"), entry.entry_id
    )
    assert device is not None
    assert device.sw_version == "0.5.7"


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_firmware_sensor_recovers_from_a_failed_first_read(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    """A failed read does not stop setup, and we try again until it is successful.

    The sensor always exists, but it is unavailable until the first good read.
    Thus one slow answer does not remove the entity until a reload.
    """
    mock_pitboss.get_firmware_version.side_effect = RuntimeError("nope")
    entry = await mock_add_config_entry()

    state = hass.states.get("sensor.mygrill_firmware_version")
    assert state is not None
    assert state.state == STATE_UNAVAILABLE

    # The time between attempts is the same as for the diagnostic values. A
    # poll before that time must not try again.
    attempts = mock_pitboss.get_firmware_version.await_count
    mock_pitboss.get_firmware_version.side_effect = None
    mock_pitboss.get_firmware_version.return_value = {"firmwareVersion": "0.5.7"}
    async_fire_time_changed(
        hass, dt_util.utcnow() + STANDBY_SCAN_INTERVAL + timedelta(seconds=1)
    )
    await hass.async_block_till_done()

    assert mock_pitboss.get_firmware_version.await_count == attempts
    state = hass.states.get("sensor.mygrill_firmware_version")
    assert state is not None
    assert state.state == STATE_UNAVAILABLE

    # That time passes, and the next read is successful. A test cannot stop
    # monotonic time, so we change the stored time.
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    assert coordinator._firmware_attempted_at is not None
    coordinator._firmware_attempted_at -= SYS_INFO_INTERVAL + 1
    async_fire_time_changed(
        hass, dt_util.utcnow() + STANDBY_SCAN_INTERVAL + timedelta(seconds=1)
    )
    await hass.async_block_till_done()

    state = hass.states.get("sensor.mygrill_firmware_version")
    assert state is not None
    assert state.state == "0.5.7"


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_controller_diagnostics(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    mock_pitboss.config.get_info.return_value = {"uptime": 3600, "ram_free": 61000}
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data({"moduleIsOn": False})
    await hass.async_block_till_done()

    uptime = hass.states.get("sensor.mygrill_controller_uptime")
    assert uptime is not None
    assert uptime.state == "3600"


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_controller_diagnostics_are_not_read_every_poll(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    """These values change slowly, so we do not read them on each poll."""
    mock_pitboss.config.get_info.return_value = {"uptime": 3600, "ram_free": 61000}
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    mock_pitboss.config.get_info.reset_mock()

    await coordinator._async_update_data()
    await coordinator._async_update_data()
    mock_pitboss.config.get_info.assert_not_awaited()


@pytest.mark.parametrize("model", ["PB2180LK"])
async def test_probes_keep_plain_numbering_without_mpc(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    """Only grills with a control port use the names MPC and P2."""
    await mock_add_config_entry()
    assert hass.states.get("sensor.mygrill_probe_1") is not None
    assert hass.states.get("sensor.mygrill_mpc") is None


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_a_late_firmware_read_reaches_the_device_page(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    """A version that arrives after setup also goes to the device registry.

    Home Assistant reads `device_info` only when it creates the device. Before
    the correction, the sensor showed the version, but the device page did not
    show it until a reload.
    """
    mock_pitboss.get_firmware_version.side_effect = RuntimeError("nope")
    entry = await mock_add_config_entry()

    registry = dr.async_get(hass)
    device = registry.async_get_device_by_identifier(
        (DOMAIN, "mygrill"), entry.entry_id
    )
    assert device is not None
    assert device.sw_version is None

    mock_pitboss.get_firmware_version.side_effect = None
    mock_pitboss.get_firmware_version.return_value = {"firmwareVersion": "0.5.7"}
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    assert coordinator._firmware_attempted_at is not None
    coordinator._firmware_attempted_at -= SYS_INFO_INTERVAL + 1
    async_fire_time_changed(
        hass, dt_util.utcnow() + STANDBY_SCAN_INTERVAL + timedelta(seconds=1)
    )
    await hass.async_block_till_done()

    device = registry.async_get_device_by_identifier(
        (DOMAIN, "mygrill"), entry.entry_id
    )
    assert device is not None
    assert device.sw_version == "0.5.7"


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_chamber_temperature_ships_disabled(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    """This sensor is disabled, because the climate entity shows the same value.

    It is useful only for a user who wants to select a different unit. The
    climate entity does not permit that.
    """
    await mock_add_config_entry()
    assert hass.states.get("sensor.mygrill_chamber_temperature") is None
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id("sensor", DOMAIN, "chamber_temp_mygrillid")
    assert entity_id is not None
    entry = registry.async_get(entity_id)
    assert entry is not None
    assert entry.disabled_by is not None


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_chamber_temperature_mirrors_the_climate_reading(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    entry = await mock_add_config_entry()
    entity_id = await enable_entity(hass, entry, "sensor", "chamber_temp_mygrillid")
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data({"isFahrenheit": True, "grillTemp": 275})
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert float(state.state) == 275.0
    assert state.attributes["unit_of_measurement"] == UnitOfTemperature.FAHRENHEIT
    climate = hass.states.get("climate.mygrill_grill_temperature")
    assert climate is not None
    assert climate.attributes["current_temperature"] == 275.0


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_chamber_temperature_null_reading_is_unknown(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    """The sensor is unknown when the board sends null for "no reading"."""
    entry = await mock_add_config_entry()
    entity_id = await enable_entity(hass, entry, "sensor", "chamber_temp_mygrillid")
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data(
        cast(StateDict, {"isFahrenheit": True, "grillTemp": None})
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNKNOWN


@pytest.mark.parametrize("model", ["PBV4PS2"])
@pytest.mark.parametrize("units", [METRIC_SYSTEM])
async def test_chamber_temperature_takes_a_unit_override(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    """The user can show this sensor in a different unit.

    The test uses a Celsius grill and a metric Home Assistant, and selects
    Fahrenheit. The climate entity gets the same registry option but ignores
    it. The test reads the two entities to show the difference.
    """
    entry = await mock_add_config_entry()
    entity_id = await enable_entity(hass, entry, "sensor", "chamber_temp_mygrillid")
    registry = er.async_get(hass)
    registry.async_update_entity_options(
        entity_id,
        "sensor",
        {"unit_of_measurement": UnitOfTemperature.FAHRENHEIT},
    )
    await hass.async_block_till_done()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data({"isFahrenheit": False, "grillTemp": 121})
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes["unit_of_measurement"] == UnitOfTemperature.FAHRENHEIT
    assert float(state.state) == pytest.approx(249.8)

    climate = hass.states.get("climate.mygrill_grill_temperature")
    assert climate is not None
    assert climate.attributes["current_temperature"] == 121.0


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_smoker_temperature_ships_disabled(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    """The sensor is disabled, because we did not compare it with real hardware."""
    await mock_add_config_entry()
    assert hass.states.get("sensor.mygrill_smoker_temperature") is None
    # Also check for a sensor that this model has. Then we know that the sensor
    # above is disabled, and that the platform is set up.
    assert hass.states.get("sensor.mygrill_mpc") is not None
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id("sensor", DOMAIN, "smoker_temp_mygrillid")
    assert entity_id is not None
    entry = registry.async_get(entity_id)
    assert entry is not None
    assert entry.disabled_by is not None


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_smoker_temperature_reads_its_own_field(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    """The smoker and the chamber temperatures are two separate values."""
    entry = await mock_add_config_entry()
    entity_id = await enable_entity(hass, entry, "sensor", "smoker_temp_mygrillid")
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data(
        {"isFahrenheit": True, "grillTemp": 275, "smokerActTemp": 180}
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert float(state.state) == 180.0
    assert state.attributes["unit_of_measurement"] == UnitOfTemperature.FAHRENHEIT
    # At the same time, the chamber has a different temperature.
    climate = hass.states.get("climate.mygrill_grill_temperature")
    assert climate is not None
    assert climate.attributes["current_temperature"] == 275.0


@pytest.mark.parametrize("model", ["PB850M"])
async def test_no_smoker_sensor_on_a_board_that_never_reports_one(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    """There is no smoker sensor for the 26 of 137 models that do not report it.

    If the sensor existed, it would always be unknown.
    """
    await mock_add_config_entry()
    registry = er.async_get(hass)
    assert (
        registry.async_get_entity_id("sensor", DOMAIN, "smoker_temp_mygrillid") is None
    )
    # Also check that the platform is set up.
    assert (
        registry.async_get_entity_id("sensor", DOMAIN, "probe1_mygrillid") is not None
    )


@pytest.mark.parametrize("model", ["PB1150PS3"])
async def test_recipe_sensors_use_typed_has_recipe_functionality(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    """Recipe sensors follow `spec.has_recipe_functionality` rather than raw JSON."""
    mock_pitboss.spec = replace(
        mock_pitboss.spec,
        has_recipe_functionality=True,
        json={},
    )
    await mock_add_config_entry()
    assert hass.states.get("sensor.mygrill_recipe_time") is not None
    assert hass.states.get("sensor.mygrill_recipe_step") is not None


@pytest.mark.parametrize("model", ["PB1150PS3"])
async def test_recipe_sensors_ignore_raw_json_when_typed_flag_is_false(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    """Raw JSON does not create recipe sensors when `has_recipe_functionality` is False."""
    mock_pitboss.spec = replace(
        mock_pitboss.spec,
        has_recipe_functionality=False,
        json={"has_recipe_functionality": 1},
    )
    await mock_add_config_entry()
    assert hass.states.get("sensor.mygrill_probe_1") is not None
    assert hass.states.get("sensor.mygrill_recipe_time") is None
    assert hass.states.get("sensor.mygrill_recipe_step") is None
