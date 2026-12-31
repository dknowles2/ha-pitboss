"""Button platform for pitboss."""

from __future__ import annotations

from homeassistant.components.button import ButtonDeviceClass, ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PROTOCOL, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DEFAULT_PROTOCOL, DOMAIN, PROTOCOL_WSS
from .coordinator import PitBossDataUpdateCoordinator
from .entity import BaseEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
):
    """Set up the button platform."""
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    assert entry.unique_id is not None
    entities: list[ButtonEntity] = [
        RestartControllerButton(coordinator, entry.unique_id)
    ]
    # This request only changes how frequently the grill sends data to the
    # Dansons relay. The button would have no effect with the other protocols.
    if entry.data.get(CONF_PROTOCOL, DEFAULT_PROTOCOL) == PROTOCOL_WSS:
        entities.append(FastUpdatesButton(coordinator, entry.unique_id))
    async_add_entities(entities)


class RestartControllerButton(BaseEntity, ButtonEntity):
    """Restarts the grill's WiFi module.

    Use this when the module stops responding. The connection stops for a short
    time. The grill continues to operate.
    """

    _attr_device_class = ButtonDeviceClass.RESTART
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "restart_controller"

    def __init__(
        self,
        coordinator: PitBossDataUpdateCoordinator,
        entry_unique_id: str,
    ) -> None:
        super().__init__(coordinator, entry_unique_id)
        self._attr_unique_id = f"restart_{entry_unique_id}"

    async def async_press(self) -> None:
        """Restart the module."""
        await self.coordinator.api.reboot()


class FastUpdatesButton(BaseEntity, ButtonEntity):
    """Asks the grill to send its status to the cloud every 5 s for 5 minutes.

    The RPC is named `PB.WiFiAwakeWDT`, but it does not keep the WiFi module
    awake. It starts a five-minute timer. While this timer runs, the firmware
    uses the short interval between status messages. The request has no effect
    when the grill is off, or when the transport is not the cloud transport.
    """

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:speedometer"
    _attr_translation_key = "request_fast_updates"

    def __init__(
        self,
        coordinator: PitBossDataUpdateCoordinator,
        entry_unique_id: str,
    ) -> None:
        super().__init__(coordinator, entry_unique_id)
        self._attr_unique_id = f"fast_updates_{entry_unique_id}"

    async def async_press(self) -> None:
        """Ask the grill to send status more frequently."""
        await self.coordinator.api.request_fast_updates()
