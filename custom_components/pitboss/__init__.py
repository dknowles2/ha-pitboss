"""
Custom integration to integrate PitBoss grills and smokers with Home Assistant.

For more details about this integration, please refer to
https://github.com/dknowles2/ha-pitboss
"""

from bleak.backends.device import BLEDevice
from homeassistant.components import bluetooth
from homeassistant.components.bluetooth.match import LOCAL_NAME
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_DEVICE_ID,
    CONF_HOST,
    CONF_MODEL,
    CONF_PASSWORD,
    CONF_PROTOCOL,
    Platform,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.typing import ConfigType
from homeassistant.helpers.update_coordinator import UpdateFailed
from pytboss import api, ble, grills, http, wss
from pytboss import socket as pb_socket
from pytboss.exceptions import InvalidGrill
from pytboss.transport import Transport

from .const import (
    DEFAULT_PROTOCOL,
    DOMAIN,
    HOST_PROTOCOLS,
    LOGGER,
    MANUFACTURER,
    PROTOCOL_BLE,
    PROTOCOL_LOCAL,
    PROTOCOL_SOCKET,
    PROTOCOL_WSS,
    parse_socket_host,
)
from .coordinator import PitBossDataUpdateCoordinator
from .services import async_register_services

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.CLIMATE,
    Platform.LIGHT,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
]


def _connect_ble(
    hass: HomeAssistant, entry: ConfigEntry, device_id: str
) -> ble.BleConnection:
    if not bluetooth.async_scanner_count(hass, connectable=True):
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="no_bluetooth_adapter",
        )

    conn = ble.BleConnection(None, loop=hass.loop)  # type: ignore

    async def reset_device(ble_device: BLEDevice) -> None:
        try:
            await conn.reset_device(ble_device)
        except Exception as ex:  # noqa: BLE001
            LOGGER.debug("Could not connect to %s over Bluetooth: %s", device_id, ex)
            return
        if conn.is_connected() and (
            coordinator := hass.data.get(DOMAIN, {}).get(entry.entry_id)
        ):
            await coordinator.async_request_refresh()

    @callback
    def _detection_callback(
        service_info: bluetooth.BluetoothServiceInfoBleak,
        change: bluetooth.BluetoothChange,
    ) -> None:
        LOGGER.debug("Bluetooth device detected: %s (%s)", service_info, change)
        if conn.is_connected():
            return
        entry.async_create_task(hass, reset_device(service_info.device))

    entry.async_on_unload(
        bluetooth.async_register_callback(
            hass,
            _detection_callback,
            bluetooth.BluetoothCallbackMatcher({LOCAL_NAME: device_id}),
            bluetooth.BluetoothScanningMode.ACTIVE,
        )
    )

    return conn


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the integration.

    The actions belong to the integration, not to one grill. Thus this function
    registers them one time, and not for each config entry.
    """
    async_register_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up one grill from its config entry."""
    hass.data.setdefault(DOMAIN, {})
    device_id = entry.data[CONF_DEVICE_ID]
    model = entry.data[CONF_MODEL]
    password = entry.data.get(CONF_PASSWORD, "")
    conn: Transport

    if (protocol := entry.data.get(CONF_PROTOCOL, DEFAULT_PROTOCOL)) == PROTOCOL_WSS:
        conn = wss.WebSocketConnection(
            device_id, session=async_get_clientsession(hass), loop=hass.loop
        )
    elif protocol == PROTOCOL_LOCAL:
        conn = http.HttpConnection(
            entry.data[CONF_HOST], session=async_get_clientsession(hass), loop=hass.loop
        )
    elif protocol == PROTOCOL_SOCKET:
        raw_host = entry.data[CONF_HOST]
        try:
            host, port = parse_socket_host(raw_host)
        except ValueError as ex:
            LOGGER.error("Invalid socket host %r: %s", raw_host, ex)
            raise ConfigEntryError(
                translation_domain=DOMAIN,
                translation_key="invalid_socket_host",
                translation_placeholders={"host": str(raw_host)},
            ) from ex
        conn = pb_socket.SocketConnection(host, port, loop=hass.loop)
    elif protocol == PROTOCOL_BLE:
        conn = _connect_ble(hass, entry, device_id)
    else:
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="unknown_protocol",
            translation_placeholders={"protocol": str(protocol)},
        )

    # The prefix in the device ID gives the name of the control board. Some
    # models were sold with two generations of board, and the two boards use
    # different data formats. A search by model name only returns the board
    # that the vendor listed most recently. That is the wrong board for each
    # grill that has the older one.
    control_board: str | None = device_id.split("-")[0]
    try:
        spec = await hass.async_add_executor_job(grills.get_grill, model, control_board)
    except InvalidGrill:
        # Old releases changed the board name for some grills. An entry from
        # one of those releases can contain a model that was never sold with
        # this prefix. For these entries, find the model by name only, as all
        # earlier releases did.
        LOGGER.warning(
            "Model %s has no variant on control board %s; "
            "using the vendor's latest listing for it",
            model,
            control_board,
        )
        control_board = None
        try:
            spec = await hass.async_add_executor_job(grills.get_grill, model, None)
        except InvalidGrill as ex:
            # Do not raise ConfigEntryNotReady here. A retry cannot help,
            # because pytboss does not know this model. The user must
            # reconfigure the entry.
            raise ConfigEntryError(
                translation_domain=DOMAIN,
                translation_key="unknown_grill_model",
                translation_placeholders={"model": str(model)},
            ) from ex

    # This constructor only sets attributes. `start()` finds the grill
    # specification. We set `spec` here so that the platforms can create
    # entities when the grill is off and `start()` is not yet successful.
    pitboss = api.PitBoss(conn, model, password=password, control_board=control_board)
    if getattr(pitboss, "spec", None) is None:
        pitboss.spec = spec
    device_info = DeviceInfo(
        identifiers={(DOMAIN, device_id)},
        name=device_id,
        model=model,
        manufacturer=MANUFACTURER,
    )
    hass.data[DOMAIN][entry.entry_id] = coordinator = PitBossDataUpdateCoordinator(
        hass,
        device_info,
        pitboss,
        # HTTP and local TCP socket have no background task that connects
        # again. Thus the poll must do it.
        reconnect_on_poll=protocol in HOST_PROTOCOLS,
    )
    try:
        await coordinator.async_config_entry_first_refresh()
    except ConfigEntryNotReady as ex:
        if ex.__cause__ is not None and not isinstance(
            ex.__cause__, (UpdateFailed, TimeoutError)
        ):
            hass.data[DOMAIN].pop(entry.entry_id, None)
            await conn.disconnect()
            await pitboss.stop()
            raise
        # It is normal for a grill to be off or unplugged. Keep the transport
        # and the coordinator. The entities load as unavailable, and become
        # available when the grill comes on.
        LOGGER.debug(
            "Grill %s is not reachable at setup (%s); continuing in background",
            device_id,
            ex.__cause__ or ex,
        )
    except Exception:
        # All other errors stop the setup, for example ConfigEntryAuthFailed.
        # Release the transport for each of them. If we do not, the socket and
        # its receive task stay open, and each retry adds one more.
        hass.data[DOMAIN].pop(entry.entry_id, None)
        await conn.disconnect()
        await pitboss.stop()
        raise

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    return True


RELOAD_OPTIONS: frozenset[str] = frozenset()
"""Options that need a reload of the entry when they change.

This set is empty because the only option, remote start, is read each time it
is used. Add an option here if its value is fixed when the entities are
created. Examples are a display unit or a poll interval.

Do not reload for all options. On Bluetooth, a reload must wait until the grill
advertises again. If the grill is asleep, all entities are unavailable until it
wakes up.
"""


async def _async_options_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload when an option that needs a reload changes."""
    if RELOAD_OPTIONS:
        await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload the entry and release its resources."""
    if unloaded := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN].pop(
            entry.entry_id
        )
        # The coordinator has its own timer. Only this call cancels it.
        await coordinator.async_shutdown()
        await coordinator.api.stop()
    return unloaded
