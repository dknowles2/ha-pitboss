"""Binary sensor platform for PitBoss."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, mpc_port_label
from .coordinator import PitBossDataUpdateCoordinator
from .entity import BaseEntity


@dataclass(frozen=True, kw_only=True)
class PBBinarySensorEntityDescription(BinarySensorEntityDescription):
    """Describes a PitBoss binary sensor entity."""

    key: Literal[
        "err1",
        "err2",
        "err3",
        "erL",
        "highTempErr",
        "fanErr",
        "hotErr",
        "motorErr",
        "noPellets",
        "motorState",
        "fanState",
        "hotState",
    ]
    device_class: BinarySensorDeviceClass | None = BinarySensorDeviceClass.PROBLEM
    entity_category: EntityCategory | None = EntityCategory.DIAGNOSTIC


ENTITY_DESCRIPTIONS = (
    PBBinarySensorEntityDescription(
        key="err1",
        icon="mdi:thermometer-alert",
    ),
    PBBinarySensorEntityDescription(
        key="err2",
        icon="mdi:thermometer-alert",
    ),
    PBBinarySensorEntityDescription(
        key="err3",
        icon="mdi:thermometer-alert",
    ),
    PBBinarySensorEntityDescription(
        key="erL",
        translation_key="startup_error",
        icon="mdi:fire-off",
    ),
    PBBinarySensorEntityDescription(
        key="highTempErr",
        translation_key="high_temperature_error",
        icon="mdi:thermometer-alert",
    ),
    PBBinarySensorEntityDescription(
        key="fanErr",
        translation_key="fan_error",
        icon="mdi:fan-alert",
    ),
    PBBinarySensorEntityDescription(
        key="hotErr",
        translation_key="igniter_error",
        icon="mdi:fire-alert",
    ),
    PBBinarySensorEntityDescription(
        key="motorErr",
        translation_key="auger_error",
        icon="mdi:cog-stop",
    ),
    PBBinarySensorEntityDescription(
        key="noPellets",
        translation_key="no_pellets",
        icon="mdi:fire-off",
    ),
    PBBinarySensorEntityDescription(
        key="motorState",
        translation_key="auger",
        device_class=BinarySensorDeviceClass.RUNNING,
        entity_category=None,
        icon="mdi:filter-cog",
    ),
    PBBinarySensorEntityDescription(
        key="fanState",
        translation_key="fan",
        device_class=BinarySensorDeviceClass.RUNNING,
        entity_category=None,
        icon="mdi:fan",
    ),
    PBBinarySensorEntityDescription(
        key="hotState",
        translation_key="igniter",
        device_class=BinarySensorDeviceClass.RUNNING,
        entity_category=None,
        icon="mdi:fire",
    ),
)


# The grill only reports errors for the first three probes.
PROBE_ERROR_KEYS = {"err1": 1, "err2": 2, "err3": 3}


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
):
    """Set up the binary sensor platform."""
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities: list[BinarySensorEntity] = []
    assert entry.unique_id is not None
    board = coordinator.api.spec.control_board
    registry = er.async_get(hass)
    for entity_description in ENTITY_DESCRIPTIONS:
        # Some boards do not report all flags. For example, PBM and PBM2 do not
        # report `erL`, so a "Startup error" sensor for them would always be
        # unknown. Ask the board which flags it reports, and do not keep a list
        # of names here. Then a change to the pytboss definitions needs no
        # change in this repo.
        if not board.emits(entity_description.key):
            # Existing installations can already have this entity in the
            # registry. If we only stop creating the entity, Home Assistant
            # keeps the registry entry and shows it as unavailable. Remove the
            # entry here so that the user does not have to delete it.
            unique_id = f"{entity_description.key}_{entry.unique_id}"
            if stale := registry.async_get_entity_id(
                Platform.BINARY_SENSOR, DOMAIN, unique_id
            ):
                registry.async_remove(stale)
            continue
        entities.append(BinarySensor(coordinator, entry.unique_id, entity_description))
    entities.append(ConnectivitySensor(coordinator, entry.unique_id))
    entities.append(MeatProbeControlSensor(coordinator, entry.unique_id))
    for probe_number in range(1, (coordinator.api.spec.meat_probes or 0) + 1):
        entities.append(
            ProbeTargetReachedSensor(coordinator, entry.unique_id, probe_number)
        )
    async_add_entities(entities)


class BinarySensor(BaseEntity, BinarySensorEntity):
    """A PitBoss binary sensor."""

    entity_description: PBBinarySensorEntityDescription

    def __init__(
        self,
        coordinator: PitBossDataUpdateCoordinator,
        entry_unique_id: str,
        entity_description: PBBinarySensorEntityDescription,
    ) -> None:
        super().__init__(coordinator, entry_unique_id)
        self.entity_description = entity_description
        self._attr_unique_id = f"{entity_description.key}_{entry_unique_id}"
        # Use the name that is printed next to the port. Then a grill with an
        # MPC port shows "P2 error" and not "Probe 2 error".
        probe_number = PROBE_ERROR_KEYS.get(entity_description.key)
        if probe_number is not None:
            if coordinator.has_mpc:
                self._attr_translation_key = "port_probe_error"
                self._attr_translation_placeholders = {
                    "port": mpc_port_label(probe_number)
                }
            else:
                self._attr_translation_key = "probe_error"
                self._attr_translation_placeholders = {
                    "probe_number": str(probe_number)
                }

    @property
    def is_on(self) -> bool | None:
        if data := self.coordinator.data:
            return data.get(self.entity_description.key)
        return None


class ConnectivitySensor(BaseEntity, BinarySensorEntity):
    """Reports whether Home Assistant can reach the grill.

    This entity stays available when the grill is disconnected. If it became
    unavailable, an automation could not use it to detect that the grill is
    offline.

    The state is `on` when the transport is connected and the grill answers
    polls. The transport is not sufficient by itself. With the cloud protocol,
    `is_connected()` only shows that the socket to the vendor's relay is open.
    The relay accepts the connection even when the grill is off.
    """

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "connectivity"

    def __init__(
        self,
        coordinator: PitBossDataUpdateCoordinator,
        entry_unique_id: str,
    ) -> None:
        super().__init__(coordinator, entry_unique_id)
        self._attr_unique_id = f"connectivity_{entry_unique_id}"

    @property
    def available(self) -> bool:
        return True

    @property
    def is_on(self) -> bool:
        return (
            bool(self.coordinator.api)
            and self.coordinator.api.is_connected()
            and self.coordinator.last_update_success
        )


class MeatProbeControlSensor(BaseEntity, BinarySensorEntity):
    """Reports whether the grill has a meat probe control port.

    This value depends only on the model, and comes from the vendor's
    catalogue. A person can see it in the name of probe 1, which is "MPC". An
    automation cannot read an entity name, so this entity gives it the same
    information.

    This entity is always available, because the value does not depend on the
    connection.
    """

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:thermometer-check"
    _attr_translation_key = "meat_probe_control"

    def __init__(
        self,
        coordinator: PitBossDataUpdateCoordinator,
        entry_unique_id: str,
    ) -> None:
        super().__init__(coordinator, entry_unique_id)
        self._attr_unique_id = f"has_mpc_{entry_unique_id}"

    @property
    def available(self) -> bool:
        return True

    @property
    def is_on(self) -> bool:
        return self.coordinator.has_mpc


class ProbeTargetReachedSensor(BaseEntity, BinarySensorEntity):
    """Reports whether a probe has reached its target temperature.

    The grill acts on the control probe only, and gives no signal for the other
    probes. This entity gives the same signal for all probes. It compares the
    probe temperature with the target. The target can come from the board, from
    the grill's own store, or from a value that Home Assistant restored.

    The state is `off`, not unknown, when there is no probe or no target. An
    automation that waits for a change from off to on does not always start
    when the old state is `unknown` or `unavailable`.
    """

    _attr_icon = "mdi:thermometer-check"

    def __init__(
        self,
        coordinator: PitBossDataUpdateCoordinator,
        entry_unique_id: str,
        probe_number: int,
    ) -> None:
        super().__init__(coordinator, entry_unique_id)
        self.probe_number = probe_number
        self._attr_unique_id = f"probe{probe_number}_target_reached_{entry_unique_id}"
        if coordinator.has_mpc:
            self._attr_translation_key = "port_probe_target_reached"
            self._attr_translation_placeholders = {"port": mpc_port_label(probe_number)}
        else:
            self._attr_translation_key = "probe_target_reached"
            self._attr_translation_placeholders = {"probe_number": str(probe_number)}

    @property
    def is_on(self) -> bool:
        data = self.coordinator.data or {}
        temperature = data.get(f"p{self.probe_number}Temp")
        target = self.coordinator.probe_target(self.probe_number)
        if not isinstance(temperature, (int, float)) or target is None:
            return False
        return temperature >= target
