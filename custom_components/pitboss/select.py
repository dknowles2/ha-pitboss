"""Select platform for pitboss."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTemperature
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.restore_state import (
    ExtraStoredData,
    RestoredExtraData,
    RestoreEntity,
)
from pytboss.api import GriddleSetTemp
from pytboss.exceptions import Error as PytbossError

from .const import DOMAIN, LOGGER, MCU_SETTLE_SECONDS
from .coordinator import PitBossDataUpdateCoordinator
from .entity import BaseEntity

# The main controller (MCU) is polled every few seconds. Give it time to
# report.

UNIT_CELSIUS = UnitOfTemperature.CELSIUS
UNIT_FAHRENHEIT = UnitOfTemperature.FAHRENHEIT

# Board commands that change the unit that the grill uses.
UNIT_COMMANDS = {
    UNIT_CELSIUS: "set-celsius",
    UNIT_FAHRENHEIT: "set-fahrenheit",
}

GRIDDLE_LEVELS: dict[str, GriddleSetTemp] = {
    "low": GriddleSetTemp.LOW,
    "medium": GriddleSetTemp.MEDIUM,
    "high": GriddleSetTemp.HIGH,
}


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
):
    """Set up the select platform."""
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    assert entry.unique_id is not None
    commands = coordinator.api.spec.control_board.commands
    entities: list[SelectEntity] = []
    if all(slug in commands for slug in UNIT_COMMANDS.values()):
        entities.append(GrillTemperatureUnitSelect(coordinator, entry.unique_id))
    if "set-griddle-temp" in commands:
        entities.append(GriddleHeatLevelSelect(coordinator, entry.unique_id))
    if entities:
        async_add_entities(entities)


class GrillTemperatureUnitSelect(BaseEntity, SelectEntity):
    """The temperature unit that the grill uses on its panel and in its reports.

    This entity changes a setting on the grill. It does not change how Home
    Assistant shows temperatures.
    """

    _attr_icon = "mdi:temperature-celsius"
    _attr_translation_key = "grill_temperature_unit"

    def __init__(
        self,
        coordinator: PitBossDataUpdateCoordinator,
        entry_unique_id: str,
    ) -> None:
        super().__init__(coordinator, entry_unique_id)
        self._attr_unique_id = f"grill_temperature_unit_{entry_unique_id}"
        # Set this on the instance, not on the class. The base class declares
        # it as an instance variable, so mypy reports an error for a
        # class-level list. A class-level list would also be shared between
        # instances.
        self._attr_options = [UNIT_CELSIUS, UNIT_FAHRENHEIT]
        self._pending_option: str | None = None
        self._cancel_settle: CALLBACK_TYPE | None = None

    async def async_added_to_hass(self) -> None:
        """Register the callback that cancels the timer on removal."""
        await super().async_added_to_hass()
        # Register this one time, not on each selection. `async_on_remove` only
        # adds to a list, so the list would grow for as long as the entity
        # exists. The callback cancels the current timer.
        self.async_on_remove(self._cancel_pending_settle)

    @callback
    def _cancel_pending_settle(self) -> None:
        if self._cancel_settle is not None:
            self._cancel_settle()
            self._cancel_settle = None

    @property
    def _reported_option(self) -> str | None:
        if data := self.coordinator.data:
            return UNIT_FAHRENHEIT if data.get("isFahrenheit", True) else UNIT_CELSIUS
        return None

    @property
    def current_option(self) -> str | None:
        # Show the requested unit until the grill confirms it. The board clears
        # its stored status when it sends a command to the MCU. The next poll
        # can still contain the old unit, and the selection would appear to go
        # back.
        return self._pending_option or self._reported_option

    @callback
    def _handle_coordinator_update(self) -> None:
        if self._pending_option and self._reported_option == self._pending_option:
            self._pending_option = None
        super()._handle_coordinator_update()

    async def async_select_option(self, option: str) -> None:
        """Change the unit that the grill uses."""
        await self.coordinator.api.set_temperature_unit(
            fahrenheit=option == UNIT_FAHRENHEIT
        )
        self._pending_option = option
        self.async_write_ha_state()
        # The MCU reports the change after a few seconds. An immediate refresh
        # would only read the cleared status. If the user makes a second
        # selection during the settle period, replace the timer. Do not start a
        # second one.
        self._cancel_pending_settle()
        self._cancel_settle = async_call_later(
            self.hass, MCU_SETTLE_SECONDS, self._async_confirm
        )

    async def _async_confirm(self, _now) -> None:
        self._cancel_settle = None
        await self.coordinator.async_request_refresh()
        # The pending value applies for one settle period only. If the grill
        # confirmed the change, `_handle_coordinator_update` has already
        # cleared the value. If the grill did not accept the change, show the
        # unit that the grill reports.
        if self._pending_option is not None:
            self._pending_option = None
            self.async_write_ha_state()


class GriddleHeatLevelSelect(BaseEntity, SelectEntity, RestoreEntity):
    """Griddle heat level selector for grills that support griddle mode.

    `StateDict` does not report a griddle heat level, so this entity remembers
    and restores the last level sent to the grill.
    """

    _attr_icon = "mdi:fire"
    _attr_translation_key = "griddle_heat_level"

    def __init__(
        self,
        coordinator: PitBossDataUpdateCoordinator,
        entry_unique_id: str,
    ) -> None:
        super().__init__(coordinator, entry_unique_id)
        self._attr_unique_id = f"griddle_heat_level_{entry_unique_id}"
        self._attr_options = list(GRIDDLE_LEVELS)

    @property
    def extra_restore_state_data(self) -> ExtraStoredData | None:
        """Persist the selected level even when the grill is offline."""
        if self._attr_current_option is None:
            return None
        return RestoredExtraData({"current_option": self._attr_current_option})

    async def async_added_to_hass(self) -> None:
        """Restore the last griddle heat level sent to the grill."""
        await super().async_added_to_hass()
        if (last_extra := await self.async_get_last_extra_data()) is not None:
            option = last_extra.as_dict().get("current_option")
            if isinstance(option, str) and option in GRIDDLE_LEVELS:
                self._attr_current_option = option
                return
        last_state = await self.async_get_last_state()
        if last_state is not None and last_state.state in GRIDDLE_LEVELS:
            self._attr_current_option = last_state.state

    async def async_select_option(self, option: str) -> None:
        """Set the griddle heat level."""
        level = GRIDDLE_LEVELS[option]
        try:
            await self.coordinator.api.set_griddle_temperature(level)
        except PytbossError as ex:
            LOGGER.error("Could not set griddle heat level: %s", ex)
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="set_griddle_heat_level_failed",
            ) from ex
        except TimeoutError as ex:
            LOGGER.error("Could not set griddle heat level: %s", ex)
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="set_griddle_heat_level_failed",
            ) from ex
        self._attr_current_option = option
        self.async_write_ha_state()
