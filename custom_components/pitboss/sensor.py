"""Sensor platform for pitboss."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from homeassistant.components.sensor import SensorEntity, SensorEntityDescription
from homeassistant.components.sensor.const import SensorDeviceClass, SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    EntityCategory,
    UnitOfInformation,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, mpc_port_label
from .coordinator import PitBossDataUpdateCoordinator
from .entity import BaseEntity


@dataclass(frozen=True, kw_only=True)
class ProbeSensorEntityDescription(SensorEntityDescription):
    """Describes a PitBoss probe sensor."""

    key: Literal["p1Temp", "p2Temp", "p3Temp", "p4Temp"]
    probe_number: int
    device_class: SensorDeviceClass = SensorDeviceClass.TEMPERATURE
    state_class: SensorStateClass = SensorStateClass.MEASUREMENT
    icon: str = "mdi:thermometer"


PROBE_ENTITY_DESCRIPTIONS = (
    ProbeSensorEntityDescription(
        key="p1Temp",
        probe_number=1,
    ),
    ProbeSensorEntityDescription(
        key="p2Temp",
        probe_number=2,
    ),
    ProbeSensorEntityDescription(
        key="p3Temp",
        probe_number=3,
    ),
    ProbeSensorEntityDescription(
        key="p4Temp",
        probe_number=4,
    ),
)


@dataclass(frozen=True, kw_only=True)
class RecipeSensorEntityDescription(SensorEntityDescription):
    """Describes a PitBoss recipe sensor."""

    key: Literal["recipeTime", "recipeStep"]
    state_class: SensorStateClass | None = SensorStateClass.MEASUREMENT


RECIPE_ENTITY_DESCRIPTIONS = (
    RecipeSensorEntityDescription(
        key="recipeTime",
        translation_key="recipe_time",
        icon="mdi:clock-outline",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        # This is a countdown. Long-term statistics of the remaining time have
        # no use.
        state_class=None,
    ),
    RecipeSensorEntityDescription(
        key="recipeStep",
        translation_key="recipe_step",
        icon="mdi:format-list-numbered",
        # This is a step number. Statistics of it have no use.
        state_class=None,
    ),
)

type PBSensorEntityDescription = (
    ProbeSensorEntityDescription | RecipeSensorEntityDescription
)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
):
    """Set up the sensor platform."""
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    assert entry.unique_id is not None
    entities: list[SensorEntity] = []
    entity_description: PBSensorEntityDescription
    for entity_description in PROBE_ENTITY_DESCRIPTIONS:
        entities.append(ProbeSensor(coordinator, entry.unique_id, entity_description))
    for description in SYS_INFO_DESCRIPTIONS:
        entities.append(SysInfoSensor(coordinator, entry.unique_id, description))
    entities.append(FirmwareSensor(coordinator, entry.unique_id))
    entities.append(ChamberTemperature(coordinator, entry.unique_id))
    # Only 111 of the 137 models in the catalogue have a board that reports
    # this field. Ask the board, and do not keep a list of names here. Then a
    # change to the pytboss definitions needs no change in this repo.
    if coordinator.api.spec.control_board.emits("smokerActTemp"):
        entities.append(SmokerTemperature(coordinator, entry.unique_id))
    if coordinator.api.spec.has_recipe_functionality:
        for entity_description in RECIPE_ENTITY_DESCRIPTIONS:
            entities.append(
                RecipeSensor(coordinator, entry.unique_id, entity_description)
            )
    async_add_entities(entities)


class BaseSensorEntity(BaseEntity, SensorEntity):
    """Base class for PitBoss sensor entities."""

    entity_description: PBSensorEntityDescription

    def __init__(
        self,
        coordinator: PitBossDataUpdateCoordinator,
        entry_unique_id: str,
        entity_description: PBSensorEntityDescription,
    ) -> None:
        super().__init__(coordinator, entry_unique_id)
        self.entity_description = entity_description

    @property
    def native_value(self) -> int | None:
        """Return the native value of the sensor."""
        if data := self.coordinator.data:
            return data.get(self.entity_description.key)
        return None


class ProbeSensor(BaseSensorEntity):
    """The temperature of one probe."""

    entity_description: ProbeSensorEntityDescription

    def __init__(
        self,
        coordinator: PitBossDataUpdateCoordinator,
        entry_unique_id: str,
        entity_description: ProbeSensorEntityDescription,
    ) -> None:
        super().__init__(coordinator, entry_unique_id, entity_description)
        self.probe_number = self.entity_description.probe_number
        self._attr_unique_id = f"probe{self.probe_number}_{entry_unique_id}"
        if coordinator.has_mpc:
            self._attr_translation_key = "port_probe"
            self._attr_translation_placeholders = {
                "port": mpc_port_label(self.probe_number)
            }
        else:
            self._attr_translation_key = "probe"
            self._attr_translation_placeholders = {
                "probe_number": str(self.probe_number)
            }

    @property
    def entity_registry_enabled_default(self) -> bool:
        """Return whether the entity is enabled when it is first added.

        This applies only when the entity is first added to the entity
        registry.
        """
        return (
            self.entity_description.probe_number
            <= self.coordinator.api.spec.meat_probes
        )

    @property
    def native_unit_of_measurement(self) -> str | None:
        if (data := self.coordinator.data) and not data.get("isFahrenheit", True):
            return UnitOfTemperature.CELSIUS
        return UnitOfTemperature.FAHRENHEIT


class ChamberTemperature(BaseEntity, SensorEntity):
    """The temperature of the grill, as a sensor entity.

    This entity is disabled by default, because the climate entity shows the
    same temperature. It exists because Home Assistant lets the user select the
    unit of a `sensor` or `number` entity, but not the unit of a `climate`
    entity. Without it, a user cannot see a Celsius grill in Fahrenheit when
    Home Assistant uses metric units. See
    https://github.com/dknowles2/ha-pitboss/issues/113.

    With this entity and the grill setpoint number, the user can select the
    unit for the temperature and for the control. The climate entity stays
    because voice control uses it (`climate/intent.py` works with that domain
    only). It also has `hvac_action`, which a sensor cannot supply.
    """

    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:thermometer"
    _attr_entity_registry_enabled_default = False
    _attr_translation_key = "chamber_temperature"

    def __init__(
        self,
        coordinator: PitBossDataUpdateCoordinator,
        entry_unique_id: str,
    ) -> None:
        super().__init__(coordinator, entry_unique_id)
        self._attr_unique_id = f"chamber_temp_{entry_unique_id}"

    @property
    def native_unit_of_measurement(self) -> str:
        return self.coordinator.grill_unit

    @property
    def native_value(self) -> float | None:
        # Check for None, not only for a missing key. The board sends null when
        # it has no reading. If the chamber sensor is disconnected, the state
        # is unknown and there is no error.
        if (data := self.coordinator.data) and (
            temp := data.get("grillTemp")
        ) is not None:
            return float(temp)
        return None


class SmokerTemperature(BaseEntity, SensorEntity):
    """The temperature of the smoke box, for boards that report it.

    This is a separate field in the data from the grill. It is not a second
    name for the chamber temperature, and the two values change independently.
    111 of the 137 models in the catalogue report it. The other models never
    report it, so `emits()` prevents an entity for them.

    This entity is disabled by default, because we have not compared the value
    with real hardware. A combo model with a separate smoke box is different
    from a pellet grill whose board only includes the field. A user who has a
    smoke box can enable the entity.
    """

    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:thermometer"
    _attr_entity_registry_enabled_default = False
    _attr_translation_key = "smoker_temperature"

    def __init__(
        self,
        coordinator: PitBossDataUpdateCoordinator,
        entry_unique_id: str,
    ) -> None:
        super().__init__(coordinator, entry_unique_id)
        self._attr_unique_id = f"smoker_temp_{entry_unique_id}"

    @property
    def native_unit_of_measurement(self) -> str:
        return self.coordinator.grill_unit

    @property
    def native_value(self) -> float | None:
        # Check for None, not only for a missing key. The board sends null when
        # it has no reading, as it does for an unplugged probe.
        if (data := self.coordinator.data) and (
            temp := data.get("smokerActTemp")
        ) is not None:
            return float(temp)
        return None


class RecipeSensor(BaseSensorEntity):
    """The progress of a recipe."""

    entity_description: RecipeSensorEntityDescription

    def __init__(
        self,
        coordinator: PitBossDataUpdateCoordinator,
        entry_unique_id: str,
        entity_description: RecipeSensorEntityDescription,
    ) -> None:
        super().__init__(coordinator, entry_unique_id, entity_description)
        self._attr_unique_id = f"{entity_description.key}_{entry_unique_id}"

    @property
    def available(self) -> bool:
        # If the key is absent, use off. The power switch uses the same
        # default.
        if data := self.coordinator.data:
            return data.get("moduleIsOn", False) and super().available
        return super().available


class FirmwareSensor(BaseEntity, SensorEntity):
    """The firmware version running on the control board."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:chip"
    _attr_translation_key = "firmware_version"

    def __init__(
        self,
        coordinator: PitBossDataUpdateCoordinator,
        entry_unique_id: str,
    ) -> None:
        super().__init__(coordinator, entry_unique_id)
        self._attr_unique_id = f"firmware_{entry_unique_id}"

    @property
    def available(self) -> bool:
        # This is unavailable only until the first successful read. The
        # coordinator tries again if the read fails during setup. The version
        # cannot change without a reload, so it stays available when the grill
        # is disconnected.
        return self.coordinator.firmware_version is not None

    @property
    def native_value(self) -> str | None:
        return self.coordinator.firmware_version


@dataclass(frozen=True, kw_only=True)
class SysInfoSensorEntityDescription(SensorEntityDescription):
    """Describes a sensor backed by the control board's system info."""

    # The key in the response to Sys.GetInfo.
    info_key: str
    entity_category: EntityCategory = EntityCategory.DIAGNOSTIC


SYS_INFO_DESCRIPTIONS = (
    SysInfoSensorEntityDescription(
        key="controller_uptime",
        info_key="uptime",
        translation_key="controller_uptime",
        icon="mdi:timer-outline",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        suggested_display_precision=0,
    ),
    SysInfoSensorEntityDescription(
        key="controller_free_memory",
        info_key="ram_free",
        translation_key="controller_free_memory",
        icon="mdi:memory",
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.KILOBYTES,
        device_class=SensorDeviceClass.DATA_SIZE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
    ),
)


class SysInfoSensor(BaseEntity, SensorEntity):
    """Diagnostic sensor backed by the control board's system info."""

    entity_description: SysInfoSensorEntityDescription

    def __init__(
        self,
        coordinator: PitBossDataUpdateCoordinator,
        entry_unique_id: str,
        entity_description: SysInfoSensorEntityDescription,
    ) -> None:
        super().__init__(coordinator, entry_unique_id)
        self.entity_description = entity_description
        self._attr_unique_id = f"{entity_description.key}_{entry_unique_id}"

    @property
    def available(self) -> bool:
        # Also check the connection. Without that check, the sensor would show
        # old values after the grill disconnects.
        return (
            super().available
            and self.entity_description.info_key in self.coordinator.sys_info
        )

    @property
    def native_value(self):
        return self.coordinator.sys_info.get(self.entity_description.info_key)
