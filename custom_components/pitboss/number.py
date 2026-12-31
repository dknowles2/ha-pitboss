"""Number platform for pitboss."""

import math
from dataclasses import dataclass
from typing import Literal

from homeassistant.components.number import (
    NumberEntity,
    NumberEntityDescription,
    NumberExtraStoredData,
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
    LOGGER,
    MCU_SETTLE_SECONDS,
    mpc_port_label,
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
    commands = coordinator.api.spec.control_board.commands
    if "set-fan-speed" in commands:
        entities.append(FanSpeedNumber(coordinator, entry.unique_id))
    for alert_description in TEMP_ALERT_DESCRIPTIONS:
        if alert_description.command in commands:
            entities.append(
                TemperatureAlertNumber(coordinator, entry.unique_id, alert_description)
            )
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
    _attr_translation_key = "chamber_setpoint"

    def __init__(
        self,
        coordinator: PitBossDataUpdateCoordinator,
        entry_unique_id: str,
    ) -> None:
        super().__init__(coordinator, entry_unique_id)
        self._attr_unique_id = f"chamber_setpoint_{entry_unique_id}"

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
        probe_number = entity_description.probe_number
        if coordinator.has_mpc:
            self._attr_translation_key = "port_probe_target"
            self._attr_translation_placeholders = {"port": mpc_port_label(probe_number)}
        else:
            self._attr_translation_key = "probe_target"
            self._attr_translation_placeholders = {"probe_number": str(probe_number)}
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
    _attr_translation_key = "fan_speed"

    def __init__(
        self,
        coordinator: PitBossDataUpdateCoordinator,
        entry_unique_id: str,
    ) -> None:
        super().__init__(coordinator, entry_unique_id)
        self._attr_unique_id = f"fan_speed_{entry_unique_id}"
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
            LOGGER.error("Could not set fan speed: %s", ex)
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="set_fan_speed_failed",
            ) from ex
        except TimeoutError as ex:
            LOGGER.error("Could not set fan speed: %s", ex)
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="set_fan_speed_failed",
            ) from ex
        self._attr_native_value = speed
        self.async_write_ha_state()


@dataclass(frozen=True, kw_only=True)
class TempAlertNumberEntityDescription(NumberEntityDescription):
    """Describes a PitBoss temperature alert threshold number entity."""

    key: Literal["high_temp_alert", "low_temp_alert"]
    command: Literal["set-high-temp-alert", "set-low-temp-alert"]
    device_class: NumberDeviceClass = NumberDeviceClass.TEMPERATURE


TEMP_ALERT_DESCRIPTIONS = (
    TempAlertNumberEntityDescription(
        key="high_temp_alert",
        command="set-high-temp-alert",
        translation_key="high_temp_alert",
        icon="mdi:thermometer-chevron-up",
    ),
    TempAlertNumberEntityDescription(
        key="low_temp_alert",
        command="set-low-temp-alert",
        translation_key="low_temp_alert",
        icon="mdi:thermometer-chevron-down",
    ),
)

DEFAULT_TEMP_ALERT_MAX_FAHRENHEIT = 650
_VALID_TEMP_UNITS = (UnitOfTemperature.CELSIUS, UnitOfTemperature.FAHRENHEIT)


class TemperatureAlertNumber(BaseEntity, RestoreNumber):
    """High or low temperature alert threshold for grills that support it.

    `StateDict` does not report alert thresholds, so this entity remembers and
    restores the last threshold sent to the grill, preserving its original unit
    across offline restarts and converting it if the grill's panel unit changes.
    """

    entity_description: TempAlertNumberEntityDescription
    _attr_native_step = 1.0
    _attr_native_min_value = 0.0

    def __init__(
        self,
        coordinator: PitBossDataUpdateCoordinator,
        entry_unique_id: str,
        entity_description: TempAlertNumberEntityDescription,
    ) -> None:
        super().__init__(coordinator, entry_unique_id)
        self.entity_description = entity_description
        self._attr_unique_id = f"{entity_description.key}_{entry_unique_id}"
        self._value: int | None = None
        self._value_unit: str | None = None

    def _max_for_unit(self, unit: str) -> float:
        accepted_f = self.coordinator.accepted_setpoints(UnitOfTemperature.FAHRENHEIT)
        max_f = max(
            float(DEFAULT_TEMP_ALERT_MAX_FAHRENHEIT),
            max(accepted_f, default=0.0),
        )
        if unit == UnitOfTemperature.FAHRENHEIT:
            return max_f
        return float(
            math.ceil(
                TemperatureConverter.convert(
                    max_f, UnitOfTemperature.FAHRENHEIT, UnitOfTemperature.CELSIUS
                )
            )
        )

    @property
    def native_unit_of_measurement(self) -> str:
        return self.coordinator.grill_unit

    @property
    def native_max_value(self) -> float:
        return self._max_for_unit(self.coordinator.grill_unit)

    @property
    def native_value(self) -> float | None:
        if self._value is None:
            return None
        unit = self.coordinator.grill_unit
        if self._value_unit and self._value_unit != unit:
            converted = round(
                TemperatureConverter.convert(float(self._value), self._value_unit, unit)
            )
            return max(0, min(int(self._max_for_unit(unit)), converted))
        return self._value

    @property
    def extra_restore_state_data(self) -> NumberExtraStoredData:
        """Persist the threshold in the unit it was set in to avoid unit-flip drift."""
        if self._value is not None and self._value_unit is not None:
            return NumberExtraStoredData(
                native_max_value=self._max_for_unit(self._value_unit),
                native_min_value=self._attr_native_min_value,
                native_step=self._attr_native_step,
                native_unit_of_measurement=self._value_unit,
                native_value=self._value,
            )
        return super().extra_restore_state_data

    async def async_added_to_hass(self) -> None:
        """Restore the last alert threshold sent to the grill."""
        await super().async_added_to_hass()
        last_data = await self.async_get_last_number_data()
        if (
            last_data is None
            or last_data.native_value is None
            or not math.isfinite(last_data.native_value)
        ):
            return
        stored_unit = last_data.native_unit_of_measurement
        if stored_unit not in _VALID_TEMP_UNITS:
            return
        restored = round(last_data.native_value)
        if 0 <= restored <= self._max_for_unit(stored_unit):
            self._value = restored
            self._value_unit = stored_unit

    async def async_set_native_value(self, value: float) -> None:
        """Send the alert threshold to the grill."""
        temp = round(value)
        is_high = self.entity_description.key == "high_temp_alert"
        translation_key = (
            "set_high_temp_alert_failed" if is_high else "set_low_temp_alert_failed"
        )
        try:
            if is_high:
                await self.coordinator.api.set_high_temp_alert(temp)
            else:
                await self.coordinator.api.set_low_temp_alert(temp)
        except PytbossError as ex:
            LOGGER.error("Could not set %s: %s", self.entity_description.key, ex)
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key=translation_key,
            ) from ex
        except TimeoutError as ex:
            LOGGER.error("Could not set %s: %s", self.entity_description.key, ex)
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key=translation_key,
            ) from ex
        self._value = temp
        self._value_unit = self.coordinator.grill_unit
        self.async_write_ha_state()
