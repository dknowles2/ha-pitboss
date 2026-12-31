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

# Conditions that make it unsafe to light the grill. Each value is a
# translation key under `exceptions` in translations/*.json.
BLOCKING_ERRORS = {
    "noPellets": "start_blocked_no_pellets",
    "highTempErr": "start_blocked_high_temp",
    "erL": "start_blocked_ignition",
    "fanErr": "start_blocked_fan",
    "motorErr": "start_blocked_auger",
    "hotErr": "start_blocked_igniter",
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
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="unknown_device",
            translation_placeholders={"device_id": device_id},
        )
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
            translation_domain=DOMAIN,
            translation_key="grill_not_loaded",
        )
    raise ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key="not_a_pitboss_grill",
        translation_placeholders={"device_id": device_id},
    )


async def _async_set_grill_password(hass: HomeAssistant, call: ServiceCall) -> None:
    """Set or remove the grill password."""
    coordinator, entry = _coordinator_for_device(hass, call.data[ATTR_DEVICE_ID])
    new_password: str = call.data[CONF_PASSWORD]

    if not coordinator.api.is_connected():
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="grill_not_connected_turn_on",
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
            translation_domain=DOMAIN,
            translation_key="password_rejected_reauth",
        ) from ex
    except Exception as ex:
        LOGGER.error("Could not set the grill password: %s", ex)
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="set_grill_password_failed",
        ) from ex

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
            translation_domain=DOMAIN,
            translation_key="remote_start_disabled",
        )

    if not coordinator.api.is_connected():
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="grill_not_connected_action",
        )

    data = coordinator.data or {}
    if data.get("moduleIsOn"):
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="grill_already_on",
        )
    for key, translation_key in BLOCKING_ERRORS.items():
        if data.get(key):
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key=translation_key,
            )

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
            translation_domain=DOMAIN,
            translation_key="password_rejected_reauth",
        ) from ex
    except Exception as ex:
        LOGGER.error("Could not start the grill: %s", ex)
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="start_grill_failed",
        ) from ex
    await coordinator.async_request_refresh()


async def _async_clear_notification(hass: HomeAssistant, call: ServiceCall) -> None:
    """Dismiss or reset one or more active notifications on the grill."""
    coordinator, entry = _coordinator_for_device(hass, call.data[ATTR_DEVICE_ID])

    if "clear-notification" not in coordinator.api.spec.control_board.commands:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="clear_notification_unsupported",
        )

    if not coordinator.api.is_connected():
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="grill_not_connected_turn_on",
        )

    mask = NotificationFlag(0)
    for name in call.data[ATTR_NOTIFICATION]:
        mask |= NOTIFICATION_FLAGS[name]
    reset: bool = call.data[ATTR_RESET]

    try:
        await coordinator.api.clear_notification(mask, reset=reset)
    except UnsupportedOperation as ex:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="clear_notification_unsupported",
        ) from ex
    except Unauthorized as ex:
        entry.async_start_reauth(hass)
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="password_rejected_reauth",
        ) from ex
    except Exception as ex:
        LOGGER.error("Could not clear notification: %s", ex)
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="clear_notification_failed",
        ) from ex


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
