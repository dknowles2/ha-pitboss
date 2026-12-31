"""Light platform for PitBoss."""

from __future__ import annotations

from typing import Any

from homeassistant.components.light import LightEntity
from homeassistant.components.light.const import ColorMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import PitBossDataUpdateCoordinator
from .entity import BaseEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
):
    """Set up the light platform."""
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    assert entry.unique_id is not None
    if coordinator.api.spec.has_lights:
        async_add_entities([GrillLight(coordinator, entry.unique_id)])


class GrillLight(BaseEntity, LightEntity):
    """The light of the grill."""

    _attr_supported_color_modes = {ColorMode.ONOFF}  # noqa: RUF012
    _attr_color_mode = ColorMode.ONOFF
    _attr_translation_key = "light"

    def __init__(
        self, coordinator: PitBossDataUpdateCoordinator, entity_unique_id: str
    ) -> None:
        super().__init__(coordinator, entity_unique_id)
        self._attr_unique_id = f"light_{entity_unique_id}"

    @property
    def available(self) -> bool:
        # BaseEntity also checks the connection. Without that check, the light
        # would show its last known state after the grill disconnects.
        return super().available

    @property
    def is_on(self) -> bool | None:
        """Return whether the light is on."""
        if data := self.coordinator.data:
            return data.get("lightState")
        return None

    async def async_turn_on(self, **_: Any) -> None:
        """Turn on the light."""
        await self.coordinator.api.turn_light_on()

    async def async_turn_off(self, **_: Any) -> None:
        """Turn off the light."""
        await self.coordinator.api.turn_light_off()
