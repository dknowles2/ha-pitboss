"""Number platform for pitboss."""

import math
from dataclasses import dataclass
from typing import Literal

from homeassistant.components.number import (
    NumberEntity,
    NumberEntityDescription,
    RestoreNumber,
)
from homeassistant.components.number.const import NumberDeviceClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE, UnitOfTemperature
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_call_later
from homeassistant.util.unit_conversion import TemperatureConverter
from pytboss.exceptions import Error as PytbossError

from .const import (
    DEFAULT_PROBE_CELSIUS_STEP,
    DEFAULT_PROBE_FAHRENHEIT_STEP,
    DEFAULT_PROBE_MAX_TEMP,
    DOMAIN,
    GRILL_CELSIUS_STEP,
    GRILL_FAHRENHEIT_STEP,
    MCU_SETTLE_SECONDS,
    probe_label,
)
from .coordinator import PitBossDataUpdateCoordinator
from .entity import BaseEntity


@dataclass(frozen=True, kw_only=True)
class PitBossNumberEntityDescription(NumberEntityDescription):
    key: Literal["p1Target", "p2Target", "p3Target", "p4Target"]
    probe_number: Literal[1, 2, 3, 4]
    device_class: NumberDeviceClass = NumberDeviceClass.TEMPERATURE
    icon: str = "mdi:thermometer"


PROBE_DESCRIPTIONS = (
    PitBossNumberEntityDescription(key="p1Target", probe_number=1),
    PitBossNumberEntityDescription(key="p2Target", probe_number=2),
    PitBossNumberEntityDescription(key="p3Target", probe_number=3),
    PitBossNumberEntityDescription(key="p4Target", probe_number=4),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
):
    """Set up the number platform."""
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    assert entry.unique_id is not None
    # No model in the catalogue has 0 probes. If an unknown grill has none, do
    # not create probe targets.
    probe_count = coordinator.api.spec.meat_probes or 0
    entities: list[NumberEntity] = [
        TargetProbeTemperature(coordinator, entry.unique_id, description)
        for description in PROBE_DESCRIPTIONS
        if description.probe_number <= probe_count
    ]
    entities.append(ChamberSetpoint(coordinator, entry.unique_id))
    if "set-fan-speed" in coordinator.api.spec.control_board.commands:
        entities.append(FanSpeedNumber(coordinator, entry.unique_id))
    async_add_entities(entities)


class ChamberSetpoint(BaseEntity, NumberEntity):
    """The setpoint of the grill, as a number entity.

    This entity is disabled by default. It controls the same setting as the
    climate entity. Home Assistant lets the user select the unit of a `number`
    entity, but not the unit of a `climate` entity. Thus, with this entity, a
    user can set the grill in Fahrenheit when Home Assistant uses Celsius. See
    https://github.com/dknowles2/ha-pitboss/issues/113. `ChamberTemperature`
    shows the temperature in the same way, and explains why the climate entity
    stays.

    The two controls send their values through the coordinator. When one
    changes, the other changes immediately.
    """

    _attr_device_class = NumberDeviceClass.TEMPERATURE
    _attr_icon = "mdi:thermometer"
    _attr_entity_registry_enabled_default = False

    def __init__(
        self,
        coordinator: PitBossDataUpdateCoordinator,
        entry_unique_id: str,
    ) -> None:
        super().__init__(coordinator, entry_unique_id)
        self._attr_unique_id = f"chamber_setpoint_{entry_unique_id}"
        self._attr_name = "Chamber setpoint"

    @property
    def native_unit_of_measurement(self) -> str:
        return self.coordinator.grill_unit

    @property
    def native_step(self) -> float:
        """Return the step in the unit that Home Assistant displays.

        `NumberEntity` converts the minimum and the maximum to the user's unit,
        but it does not convert `native_step`. If we used the step for the
        grill's unit, a step of five Fahrenheit degrees could become five
        Celsius degrees. Thus we use `unit_of_measurement`. It contains the
        user's selected unit, or the unit of the Home Assistant unit system if
        the user did not select one.
        """
        if self.unit_of_measurement == UnitOfTemperature.FAHRENHEIT:
            return float(GRILL_FAHRENHEIT_STEP)
        return float(GRILL_CELSIUS_STEP)

    @property
    def _accepted_setpoints(self) -> list[float]:
        return self.coordinator.accepted_setpoints(self.coordinator.grill_unit)

    @property
    def native_min_value(self) -> float:
        # The limits come from the setpoint list, as for the climate entity.
        return min(self._accepted_setpoints)

    @property
    def native_max_value(self) -> float:
        return max(self._accepted_setpoints)

    @property
    def native_value(self) -> float | None:
        return self.coordinator.grill_setpoint()

    async def async_set_native_value(self, value: float) -> None:
        await self.coordinator.async_set_grill_setpoint(value)


class TargetProbeTemperature(BaseEntity, RestoreNumber):
    """The target temperature of one probe.

    This entity is available when the probe is not plugged in. The grill
    accepts a target for an empty port, so the user can set it before the probe
    goes into the meat.
    """

    def __init__(
        self,
        coordinator: PitBossDataUpdateCoordinator,
        entry_unique_id: str,
        entity_description: PitBossNumberEntityDescription,
    ) -> None:
        super().__init__(coordinator, entry_unique_id)
        self.entity_description: PitBossNumberEntityDescription = entity_description
        self._attr_unique_id = f"{entity_description.key}_{entry_unique_id}"
        label = probe_label(coordinator.has_mpc, entity_description.probe_number)
        self._attr_name = f"{label} target"
        self._pending_value: int | None = None
        self._pending_unit: str | None = None
        self._cancel_settle: CALLBACK_TYPE | None = None

    async def async_added_to_hass(self) -> None:
        """Restore the last target that Home Assistant set for this probe.

        The grill clears its own store when it goes off. Without this function,
        a target that the user set while the grill was off would be lost when
        Home Assistant restarts. If the grill has a target, that target
        replaces the restored value.
        """
        await super().async_added_to_hass()
        # Register this one time, not on each set. `async_on_remove` only adds
        # to a list, so the list would grow for as long as the entity exists.
        self.async_on_remove(self._cancel_pending_settle)
        probe_number = self.entity_description.probe_number
        if self.coordinator.probe_target(probe_number) is not None:
            return
        last_data = await self.async_get_last_number_data()
        if last_data is None or last_data.native_value is None:
            return
        # `probe_targets` contains values in the grill's unit. The restored
        # value has the unit that was displayed at that time. The grill's unit
        # can be different now.
        value = last_data.native_value
        stored_unit = last_data.native_unit_of_measurement
        if stored_unit and stored_unit != self.coordinator.grill_unit:
            value = TemperatureConverter.convert(
                value, stored_unit, self.coordinator.grill_unit
            )
        self.coordinator.note_restored_target(probe_number, round(value))

    @callback
    def _cancel_pending_settle(self) -> None:
        if self._cancel_settle is not None:
            self._cancel_settle()
            self._cancel_settle = None

    @property
    def native_unit_of_measurement(self) -> str:
        """Return the unit of measurement of the entity."""
        return self.coordinator.grill_unit

    @property
    def native_step(self) -> float:
        """Return the step size of the number."""
        if self.native_unit_of_measurement == UnitOfTemperature.FAHRENHEIT:
            return DEFAULT_PROBE_FAHRENHEIT_STEP
        return DEFAULT_PROBE_CELSIUS_STEP

    @property
    def native_value(self) -> float | None:
        """Return the target of the probe, in the grill's unit.

        The value is an int. A float would change the state from "165" to
        "165.0".

        This property shows the requested value until the grill confirms it.
        `probe_target` uses the board's `pNTarget` first, and for a short time
        that is still the old value. If we showed it, the slider would go back
        to the old setting.
        """
        if self._pending_value is not None:
            return self._pending_value
        return self.coordinator.probe_target(self.entity_description.probe_number)

    @callback
    def _handle_coordinator_update(self) -> None:
        # If the unit changes, the pending value is no longer correct. The
        # climate entity does the same. In all cases, the target that the grill
        # reports is used.
        if self._pending_value is not None and (
            self.coordinator.grill_unit != self._pending_unit
            or self.coordinator.probe_target(self.entity_description.probe_number)
            == self._pending_value
        ):
            self._pending_value = None
        super()._handle_coordinator_update()

    async def async_set_native_value(self, value: float) -> None:
        """Set the target for this probe."""
        target = round(value)
        await self.coordinator.async_set_probe_target(
            self.entity_description.probe_number, target
        )
        self._pending_value = target
        self._pending_unit = self.coordinator.grill_unit
        # Other entities also read the coordinator. The target-reached sensor
        # uses the grill's target, not this pending value.
        self.coordinator.async_update_listeners()
        # If the user sets a second value during the settle period, replace the
        # timer. Do not start a second one.
        self._cancel_pending_settle()
        self._cancel_settle = async_call_later(
            self.hass, MCU_SETTLE_SECONDS, self._async_confirm
        )

    async def _async_confirm(self, _now) -> None:
        self._cancel_settle = None
        await self.coordinator.async_request_refresh()
        # The pending value applies for one settle period only. If the grill
        # confirmed the value, `_handle_coordinator_update` has already cleared
        # it. If the grill did not accept the value, show the value that the
        # grill reports.
        if self._pending_value is not None:
            self._pending_value = None
            self.async_write_ha_state()

    @property
    def native_min_value(self) -> float:
        """Return the lowest target that the user can set.

        This is one step above the value that the board uses for "no target".
        `probe_target` ignores that value. If the user could set it, the entity
        would become unknown after the settle period. The value comes from the
        coordinator, in the grill's unit, so this limit and `probe_target`
        always agree.
        """
        return float(self.coordinator.probe_target_floor + 1)

    @property
    def native_max_value(self) -> float:
        """Return the highest target that the user can set."""
        return TemperatureConverter.convert(
            DEFAULT_PROBE_MAX_TEMP,
            UnitOfTemperature.FAHRENHEIT,
            self.native_unit_of_measurement,
        )


class FanSpeedNumber(BaseEntity, RestoreNumber):
    """Target fan speed percentage for grills that support fan mode.

    `StateDict` does not report a numeric fan speed, so this entity remembers
    and restores the last speed sent to the grill.
    """

    _attr_icon = "mdi:fan"
    _attr_native_unit_of_measurement = PERCENTAGE

    def __init__(
        self,
        coordinator: PitBossDataUpdateCoordinator,
        entry_unique_id: str,
    ) -> None:
        super().__init__(coordinator, entry_unique_id)
        self._attr_unique_id = f"fan_speed_{entry_unique_id}"
        self._attr_name = "Fan speed"
        spec = coordinator.api.spec
        raw_min = spec.fan_mode_min_speed
        raw_max = spec.fan_mode_max_speed
        min_val = raw_min if raw_min is not None and 0 <= raw_min <= 100 else 0
        max_val = raw_max if raw_max is not None and 0 <= raw_max <= 100 else 100
        if min_val > max_val:
            min_val, max_val = 0, 100
        raw_step = spec.fan_mode_speed_step
        step = raw_step if raw_step is not None and raw_step > 0 else 1
        if max_val > min_val and step > max_val - min_val:
            step = 1
        self._attr_native_min_value = float(min_val)
        self._attr_native_max_value = float(max_val)
        self._attr_native_step = float(step)

    async def async_added_to_hass(self) -> None:
        """Restore the last fan speed sent to the grill."""
        await super().async_added_to_hass()
        last_data = await self.async_get_last_number_data()
        if (
            last_data is None
            or last_data.native_value is None
            or not math.isfinite(last_data.native_value)
        ):
            return
        restored = round(last_data.native_value)
        if self._attr_native_min_value <= restored <= self._attr_native_max_value:
            self._attr_native_value = restored

    async def async_set_native_value(self, value: float) -> None:
        """Set the target fan speed percentage."""
        speed = round(value)
        try:
            await self.coordinator.api.set_fan_speed(speed)
        except PytbossError as ex:
            raise HomeAssistantError(f"Could not set fan speed: {ex}") from ex
        except TimeoutError as ex:
            raise HomeAssistantError(f"Could not set fan speed: {ex}") from ex
        self._attr_native_value = speed
        self.async_write_ha_state()
