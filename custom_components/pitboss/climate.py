"""Climate platform for PitBoss."""

from __future__ import annotations

from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityDescription,
)
from homeassistant.components.climate.const import (
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, GRILL_CELSIUS_STEP, GRILL_FAHRENHEIT_STEP, LOGGER
from .coordinator import PitBossDataUpdateCoordinator
from .entity import BaseEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
):
    """Set up the climate platform."""
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    assert entry.unique_id is not None
    async_add_entities([GrillClimate(coordinator, entry.unique_id)])


class GrillClimate(BaseEntity, ClimateEntity):
    """Controls the temperature of the grill."""

    _attr_hvac_modes = [HVACMode.HEAT, HVACMode.OFF]  # noqa: RUF012
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE | ClimateEntityFeature.TURN_OFF
    )

    def __init__(
        self,
        coordinator: PitBossDataUpdateCoordinator,
        entry_unique_id: str,
    ) -> None:
        super().__init__(coordinator, entry_unique_id)
        self.entity_description = ClimateEntityDescription(
            key="grill_temperature",
            translation_key="grill_temperature",
        )
        self._attr_unique_id = f"{self.entity_description.key}_{entry_unique_id}"

    @property
    def _accepted_setpoints(self) -> list[float]:
        return self.coordinator.accepted_setpoints(self.native_temperature_unit)

    @property
    def extra_state_attributes(self) -> dict[str, list[float]] | None:
        """Return the accepted setpoints and optional smoke-mode temperatures.

        Both lists are in the grill's native temperature unit. The board
        ignores setpoints outside `allowed_setpoints`; `smoke_mode_temps` is
        informational when declared by the model.
        """
        attrs: dict[str, list[float]] = {}
        if accepted := self._accepted_setpoints:
            attrs["allowed_setpoints"] = accepted
        if smoke_temps := self.coordinator.smoke_mode_temps(
            self.native_temperature_unit
        ):
            attrs["smoke_mode_temps"] = smoke_temps
        return attrs or None

    @property
    def target_temperature_step(self) -> float:
        if self.native_temperature_unit == UnitOfTemperature.FAHRENHEIT:
            return float(GRILL_FAHRENHEIT_STEP)
        else:
            return float(GRILL_CELSIUS_STEP)

    @property
    def min_temp(self) -> float:
        # The limits come from the setpoint list, and there is no fallback. All
        # grills in the catalogue have a list for each unit. `Grill.from_dict`
        # raises an error for a grill without one, so no entity can exist for
        # it. `allowed_setpoints` and the rounding use the same list, so the
        # three always agree.
        return min(self._accepted_setpoints)

    @property
    def max_temp(self) -> float:
        return max(self._accepted_setpoints)

    # The three `native_` properties below give the unit that the grill uses,
    # and the temperatures in that unit. Home Assistant converts them to the
    # user's unit.
    #
    # Home Assistant 2026.11 renamed these properties. The state attributes
    # keep their old names (`current_temperature` and `temperature`). The old
    # properties `temperature_unit`, `current_temperature` and
    # `target_temperature` are now `Final` on ClimateEntity, so mypy reports an
    # error if you override them. Home Assistant 2027.11 removes them.
    @property
    def native_temperature_unit(self) -> str:
        # If the flag is absent, use Fahrenheit. pytboss uses the same default
        # when it rounds setpoints. Thus the unit that we show and the unit
        # that we send agree, even when the state contains only a status frame.
        if (data := self.coordinator.data) and not data.get("isFahrenheit", True):
            return UnitOfTemperature.CELSIUS
        return UnitOfTemperature.FAHRENHEIT

    @property
    def native_current_temperature(self) -> float | None:
        # Check for None, not only for a missing key. The board sends 960 when
        # it has no reading, and the parsing routine changes that to null. An
        # unplugged probe gives the same result. `float(None)` would raise an
        # error on each state update.
        if (data := self.coordinator.data) and (
            temp := data.get("grillTemp")
        ) is not None:
            return float(temp)
        return None

    @property
    def native_target_temperature(self) -> float | None:
        """The setpoint of the grill, or the one that the user just requested.

        The coordinator holds the requested value because the grill setpoint
        number controls the same setting. If each entity held its own value,
        the other entity would show the old setpoint until the settle period
        ends.
        """
        return self.coordinator.grill_setpoint()

    async def async_set_temperature(self, **kwargs) -> None:
        if (temp := kwargs.get(ATTR_TEMPERATURE)) is None:
            return
        await self.coordinator.async_set_grill_setpoint(float(temp))

    async def async_turn_off(self) -> None:
        """Turn off the grill."""
        # Do not change the setpoint. It is the user's setting. It has no
        # effect while the grill is off, and the grill uses it the next time it
        # is lit.
        await self.coordinator.api.turn_grill_off()

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set the HVAC mode."""
        if hvac_mode == HVACMode.OFF:
            await self.async_turn_off()
        elif hvac_mode == HVACMode.HEAT:
            LOGGER.warning(
                "Not lighting the grill from here. Use the pitboss.start_grill "
                "action, which has to be enabled in the integration options first."
            )

    @property
    def hvac_mode(self) -> HVACMode | None:
        if data := self.coordinator.data:
            if data.get("moduleIsOn", False):
                return HVACMode.HEAT
            else:
                return HVACMode.OFF
        return None

    @property
    def hvac_action(self) -> HVACAction | None:
        if data := self.coordinator.data:
            if data.get("hotState", False):
                return HVACAction.HEATING
            elif not data.get("moduleIsOn", False) and data.get("fanState", False):
                return HVACAction.COOLING
            elif data.get("fanState", False):
                return HVACAction.FAN
            elif not data.get("moduleIsOn", False):
                return HVACAction.OFF
            else:
                return HVACAction.IDLE
        return None
