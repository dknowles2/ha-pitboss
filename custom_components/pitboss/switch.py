"""Switch platform for pitboss."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import (
    SwitchDeviceClass,
    SwitchEntity,
    SwitchEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, LOGGER
from .coordinator import PitBossDataUpdateCoordinator
from .entity import BaseEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
):
    """Set up the switch platform."""
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    assert entry.unique_id is not None
    entities: list[BaseSwitchEntity] = [PowerSwitch(coordinator, entry.unique_id)]
    if "turn-primer-motor-on" in coordinator.api.spec.control_board.commands:
        entities.append(PrimerSwitch(coordinator, entry.unique_id))
    async_add_entities(entities)


class BaseSwitchEntity(BaseEntity, SwitchEntity):
    """Base class for PitBoss switches."""

    def __init__(
        self, coordinator: PitBossDataUpdateCoordinator, entry_unique_id: str
    ) -> None:
        super().__init__(coordinator, entry_unique_id)
        self._attr_unique_id = f"{self.entity_description.key}_{self.entry_unique_id}"

    @property
    def is_on(self) -> bool | None:
        if data := self.coordinator.data:
            return bool(data.get(self.entity_description.key, False))
        return None

    @property
    def available(self) -> bool:
        """Return whether the switch is available.

        Do not check `moduleIsOn` here. The power switch shows that same value,
        so with the check it became unavailable when the grill went off. It
        could never show `off`, and an automation could not detect that the
        grill went off.
        """
        return super().available


class PowerSwitch(BaseSwitchEntity):
    """Turns the grill off. It cannot turn the grill on."""

    entity_description = SwitchEntityDescription(
        key="moduleIsOn",
        translation_key="module_power",
        device_class=SwitchDeviceClass.SWITCH,
    )

    async def async_turn_on(self, **_: Any) -> None:
        """Log a warning. This switch does not light the grill."""
        LOGGER.warning(
            "Not lighting the grill from here. Use the pitboss.start_grill "
            "action, which has to be enabled in the integration options first."
        )

    async def async_turn_off(self, **_: Any) -> None:
        """Turn off the grill."""
        # Do not change the setpoint. See GrillClimate.async_turn_off.
        await self.coordinator.api.turn_grill_off()


class PrimerSwitch(BaseSwitchEntity):
    """Controls the primer motor."""

    entity_description = SwitchEntityDescription(
        key="primeState",
        translation_key="prime",
        device_class=SwitchDeviceClass.SWITCH,
    )

    async def async_turn_on(self, **_: Any) -> None:
        """Turn on the primer motor."""
        await self.coordinator.api.turn_primer_motor_on()

    async def async_turn_off(self, **_: Any) -> None:
        """Turn off the primer motor."""
        await self.coordinator.api.turn_primer_motor_off()
