"""Services for pitboss."""

from __future__ import annotations

import probatio
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_DEVICE_ID, CONF_PASSWORD
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from pytboss.api import NotificationFlag
from pytboss.exceptions import Unauthorized, UnsupportedOperation

from .const import CONF_ENABLE_REMOTE_START, DOMAIN, LOGGER
from .coordinator import PitBossDataUpdateCoordinator

SERVICE_CLEAR_NOTIFICATION = "clear_notification"
SERVICE_SET_GRILL_PASSWORD = "set_grill_password"
SERVICE_START_GRILL = "start_grill"

ATTR_NOTIFICATION = "notification"
ATTR_RESET = "reset"

NOTIFICATION_FLAGS: dict[str, NotificationFlag] = {
    "grill_temperature_reached": NotificationFlag.GRILL_TEMPERATURE_REACHED,
    "probe_1_temperature_reached": NotificationFlag.PROBE_1_TEMPERATURE_REACHED,
    "probe_2_temperature_reached": NotificationFlag.PROBE_2_TEMPERATURE_REACHED,
    "probe_3_temperature_reached": NotificationFlag.PROBE_3_TEMPERATURE_REACHED,
    "probe_4_temperature_reached": NotificationFlag.PROBE_4_TEMPERATURE_REACHED,
    "high_temperature_alert": NotificationFlag.HIGH_TEMPERATURE_ALERT,
    "low_temperature_alert": NotificationFlag.LOW_TEMPERATURE_ALERT,
    "ready_alert": NotificationFlag.READY_ALERT,
}

CLEAR_NOTIFICATION_SCHEMA = probatio.Schema(
    {
        probatio.Required(ATTR_DEVICE_ID): cv.string,
        probatio.Required(ATTR_NOTIFICATION): probatio.All(
            cv.ensure_list,
            probatio.Length(min=1),
            [probatio.In(NOTIFICATION_FLAGS)],
        ),
        probatio.Optional(ATTR_RESET, default=False): cv.boolean,
    }
)

# Conditions that make it unsafe to light the grill. The board would probably
# refuse or fail, but an error from here tells the user the reason.
BLOCKING_ERRORS = {
    "noPellets": "the hopper reports no pellets",
    "highTempErr": "the grill reports a high temperature error",
    "erL": "the grill reports an ignition (ErL) error",
    "fanErr": "the grill reports a fan error",
    "motorErr": "the grill reports an auger error",
    "hotErr": "the grill reports an igniter error",
}

START_GRILL_SCHEMA = probatio.Schema({probatio.Required(ATTR_DEVICE_ID): cv.string})

SET_GRILL_PASSWORD_SCHEMA = probatio.Schema(
    {
        probatio.Required(ATTR_DEVICE_ID): cv.string,
        # Omit this field, or use an empty string, to remove the password.
        probatio.Optional(CONF_PASSWORD, default=""): cv.string,
    }
)


def _coordinator_for_device(
    hass: HomeAssistant, device_id: str
) -> tuple[PitBossDataUpdateCoordinator, ConfigEntry]:
    """Return the coordinator and config entry for a PitBoss device.

    This returns the entry and not only its ID, so the caller always has the
    two together.
    """
    device = dr.async_get(hass).async_get(device_id)
    if device is None:
        raise ServiceValidationError(f"Unknown device: {device_id}")
    ours = False
    for entry_id in device.config_entries:
        entry = hass.config_entries.async_get_entry(entry_id)
        if entry is None or entry.domain != DOMAIN:
            continue
        ours = True
        coordinator = hass.data.get(DOMAIN, {}).get(entry_id)
        if coordinator is not None:
            return coordinator, entry
    if ours:
        # The device is correct, but its entry is not loaded. For example, the
        # grill is off and setup will try again, or the entry is disabled. Do
        # not say "not a PitBoss grill" here. That message made users look for
        # an error in their automation and not at the grill.
        raise HomeAssistantError(
            "The grill is not loaded yet; it may be off or still connecting."
        )
    raise ServiceValidationError(f"Device {device_id} is not a PitBoss grill")


async def _async_set_grill_password(hass: HomeAssistant, call: ServiceCall) -> None:
    """Set or remove the grill password."""
    coordinator, entry = _coordinator_for_device(hass, call.data[ATTR_DEVICE_ID])
    new_password: str = call.data[CONF_PASSWORD]

    if not coordinator.api.is_connected():
        raise HomeAssistantError(
            "The grill is not connected; turn it on and try again."
        )

    try:
        await coordinator.api.set_grill_password(new_password)
    except Unauthorized as ex:
        # The grill needs its current password before it changes the password.
        # Thus this error means that Home Assistant has the wrong password.
        # Start the reauth flow, because that is the only way for the user to
        # correct it.
        entry.async_start_reauth(hass)
        raise HomeAssistantError(
            "The grill rejected the password Home Assistant holds. "
            "Enter the current one and try again."
        ) from ex
    except Exception as ex:
        raise HomeAssistantError(f"Could not set the grill password: {ex}") from ex

    # Save the new password in the config entry. If we do not, Home Assistant
    # uses the old password after a restart, and the grill rejects all
    # commands.
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, CONF_PASSWORD: new_password}
    )
    LOGGER.info("Grill password %s", "removed" if not new_password else "updated")


async def _async_start_grill(hass: HomeAssistant, call: ServiceCall) -> None:
    """Light the grill, if the user enabled remote start."""
    coordinator, entry = _coordinator_for_device(hass, call.data[ATTR_DEVICE_ID])

    if not entry.options.get(CONF_ENABLE_REMOTE_START, False):
        raise ServiceValidationError(
            "Remote start is disabled. Enable it in the integration options "
            "first, and only if you accept lighting the grill without "
            "standing next to it."
        )

    if not coordinator.api.is_connected():
        raise HomeAssistantError("The grill is not connected.")

    data = coordinator.data or {}
    if data.get("moduleIsOn"):
        raise HomeAssistantError("The grill is already on.")
    for key, reason in BLOCKING_ERRORS.items():
        if data.get(key):
            raise HomeAssistantError(f"Refusing to start: {reason}.")

    LOGGER.warning(
        "Lighting the grill remotely. Make sure the lid is open and the burn "
        "pot is clear of unburned pellets."
    )
    try:
        await coordinator.api.turn_grill_on()
    except Unauthorized as ex:
        # Home Assistant has the wrong password, as in set_grill_password. A
        # retry cannot help. Start the reauth flow so that the user can correct
        # the password.
        entry.async_start_reauth(hass)
        raise HomeAssistantError(
            "The grill rejected the password Home Assistant holds. "
            "Enter the current one and try again."
        ) from ex
    except Exception as ex:
        raise HomeAssistantError(f"Could not start the grill: {ex}") from ex
    await coordinator.async_request_refresh()


async def _async_clear_notification(hass: HomeAssistant, call: ServiceCall) -> None:
    """Dismiss or reset one or more active notifications on the grill."""
    coordinator, entry = _coordinator_for_device(hass, call.data[ATTR_DEVICE_ID])

    if "clear-notification" not in coordinator.api.spec.control_board.commands:
        raise ServiceValidationError(
            "This grill does not support clearing notifications."
        )

    if not coordinator.api.is_connected():
        raise HomeAssistantError(
            "The grill is not connected; turn it on and try again."
        )

    mask = NotificationFlag(0)
    for name in call.data[ATTR_NOTIFICATION]:
        mask |= NOTIFICATION_FLAGS[name]
    reset: bool = call.data[ATTR_RESET]

    try:
        await coordinator.api.clear_notification(mask, reset=reset)
    except UnsupportedOperation as ex:
        raise HomeAssistantError(
            "This grill does not support clearing notifications."
        ) from ex
    except Unauthorized as ex:
        entry.async_start_reauth(hass)
        raise HomeAssistantError(
            "The grill rejected the password Home Assistant holds. "
            "Enter the current one and try again."
        ) from ex
    except Exception as ex:
        raise HomeAssistantError(f"Could not clear notification: {ex}") from ex


@callback
def async_register_services(hass: HomeAssistant) -> None:
    """Register PitBoss services."""

    async def handle_clear_notification(call: ServiceCall) -> None:
        await _async_clear_notification(hass, call)

    hass.services.async_register(
        DOMAIN,
        SERVICE_CLEAR_NOTIFICATION,
        handle_clear_notification,
        schema=CLEAR_NOTIFICATION_SCHEMA,
    )

    async def handle_start_grill(call: ServiceCall) -> None:
        await _async_start_grill(hass, call)

    hass.services.async_register(
        DOMAIN, SERVICE_START_GRILL, handle_start_grill, schema=START_GRILL_SCHEMA
    )

    async def handle_set_grill_password(call: ServiceCall) -> None:
        await _async_set_grill_password(hass, call)

    hass.services.async_register(
        DOMAIN,
        SERVICE_SET_GRILL_PASSWORD,
        handle_set_grill_password,
        schema=SET_GRILL_PASSWORD_SCHEMA,
    )
