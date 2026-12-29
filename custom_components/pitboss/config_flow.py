"""Config flow for PitBoss."""

from __future__ import annotations

from asyncio import timeout
from collections.abc import Mapping
from typing import Any

import probatio
from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import (
    CONF_DEVICE_ID,
    CONF_HOST,
    CONF_MODEL,
    CONF_PASSWORD,
    CONF_PROTOCOL,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import SelectSelector, SelectSelectorConfig
from pytboss import api, grills, http, wss
from pytboss import socket as pb_socket
from pytboss.exceptions import (
    GrillUnavailable,
    NotConnectedError,
    RPCError,
    Unauthorized,
)
from pytboss.transport import Transport

from .const import (
    ALL_PROTOCOLS,
    CONF_ENABLE_REMOTE_START,
    DEFAULT_PROTOCOL,
    DOMAIN,
    HOST_PROTOCOLS,
    LOGGER,
    PROTOCOL_LOCAL,
    PROTOCOL_SOCKET,
    PROTOCOL_WSS,
    parse_socket_host,
)

VALIDATION_TIMEOUT = 10.0
"""Seconds to wait for an answer before we report that the address is wrong."""


async def _validate_local(protocol: str, host: str) -> dict[str, str] | None:
    """Check that a grill answers at `host` for local HTTP or TCP socket.

    This function tries to connect (and for TCP socket, sends `RPC.Ping`). It
    does not read `http.enable`, because there is no other connection to read
    it with at this point. If the grill's local interface is disabled or not
    supported by its firmware, the user sees the same error as for a wrong
    address.
    """
    if protocol not in HOST_PROTOCOLS:
        return None
    if not host:
        return {CONF_HOST: "host_required"}
    if protocol == PROTOCOL_SOCKET:
        try:
            parsed_host, port = parse_socket_host(host)
        except ValueError:
            return {CONF_HOST: "invalid_host"}
        conn: Transport = pb_socket.SocketConnection(
            parsed_host, port, timeout=VALIDATION_TIMEOUT
        )
    else:
        # Use a short time limit, not the 30 s default of the transport. The
        # form stays open during this time, and an address that does not answer
        # is a common error.
        conn = http.HttpConnection(host, timeout=VALIDATION_TIMEOUT)
    try:
        async with timeout(VALIDATION_TIMEOUT):
            await conn.connect()
            if protocol == PROTOCOL_SOCKET:
                await conn.send_command("RPC.Ping", {}, timeout=VALIDATION_TIMEOUT)
    except Unauthorized:
        # A device answered with RPC, but refused the connection. This is rare,
        # because only some Mongoose builds refuse at the HTTP layer. "No grill
        # answered" would be incorrect here.
        LOGGER.debug("Grill at %s rejected the connection", host)
        return {CONF_HOST: "invalid_auth"}
    except GrillUnavailable:
        LOGGER.debug("No grill answering socket at %s", host)
        return {CONF_HOST: "cannot_connect"}
    except NotConnectedError:
        LOGGER.debug("No grill answering RPC at %s", host)
        return {CONF_HOST: "cannot_connect"}
    except TimeoutError:
        # The transport and aiohttp each have a time limit. If the transport's
        # `asyncio.timeout` ends first, the error is a TimeoutError and not a
        # `NotConnectedError`. For the user, the two errors mean the same:
        # there was no answer.
        #
        # Keep this handler separate from the one above. `ruff format` can
        # change `except (A, B):` to the PEP 758 syntax, which only Python 3.14
        # can parse. This module must import on all Python versions that we
        # support.
        LOGGER.debug("No grill answering RPC at %s", host)
        return {CONF_HOST: "cannot_connect"}
    except RPCError:
        # A device answered, but not with JSON-RPC. For example, a router's
        # admin page answers with status 200 and HTML.
        LOGGER.debug("Something at %s answered, but not as a grill", host)
        return {CONF_HOST: "not_a_grill"}
    finally:
        await conn.disconnect()
    return None


async def _password_rejected(
    hass: HomeAssistant, data: Mapping[str, Any], password: str
) -> bool:
    """Return whether the grill rejects `password`.

    This function calls `PB.GetState`, which needs the password. The
    coordinator polls with the same call. Thus a password that is accepted here
    also works after the reload.

    The result is True only when the grill clearly rejects the password.
    Sometimes we cannot ask the grill: it can be off or out of range. On
    Bluetooth, the loaded entry can hold the only connection that the grill
    permits. In these cases we save the password without a check, and the
    reload checks it. If we refused it, the user could not complete the repair
    until the grill is on.
    """
    session = async_get_clientsession(hass)
    protocol = data.get(CONF_PROTOCOL, DEFAULT_PROTOCOL)
    conn: Transport
    if protocol == PROTOCOL_WSS:
        conn = wss.WebSocketConnection(
            data[CONF_DEVICE_ID], session=session, loop=hass.loop
        )
    elif protocol == PROTOCOL_LOCAL:
        conn = http.HttpConnection(
            data[CONF_HOST], session=session, timeout=VALIDATION_TIMEOUT
        )
    elif protocol == PROTOCOL_SOCKET:
        try:
            parsed_host, port = parse_socket_host(data[CONF_HOST])
        except ValueError:
            return False
        conn = pb_socket.SocketConnection(
            parsed_host, port, timeout=VALIDATION_TIMEOUT, loop=hass.loop
        )
    else:
        return False
    # Use a new transport and a new `PitBoss`, not those of the coordinator.
    # The password cannot change after construction. Also, a second `PitBoss`
    # on the same transport would replace the state callbacks of the first.
    grill = api.PitBoss(
        conn,
        data[CONF_MODEL],
        password=password,
        control_board=data[CONF_DEVICE_ID].split("-")[0],
    )
    try:
        async with timeout(VALIDATION_TIMEOUT):
            await grill.start()
            await grill.get_state()
    except Unauthorized:
        return True
    except Exception as ex:  # noqa: BLE001
        LOGGER.debug("Could not check the password against the grill: %s", ex)
        return False
    finally:
        await grill.stop()
    return False


def _models_on_board(control_board: str) -> list[str]:
    """Return the model names that are sold with this control board.

    This is a module-level function so that it can run in the executor.
    """
    return [g.name for g in grills.get_grills(control_board=control_board)]


class PitBossFlowHandler(ConfigFlow, domain=DOMAIN):
    """Config flow for PitBoss."""

    @staticmethod
    def async_get_options_flow(config_entry: ConfigEntry) -> PitBossOptionsFlow:
        """Return the options flow handler."""
        return PitBossOptionsFlow()

    VERSION = 1
    MINOR_VERSION = 3

    _device_id: str = ""

    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        """Handle the Bluetooth discovery step."""
        self._device_id = discovery_info.name
        await self.async_set_unique_id(self._device_id.lower())
        self._abort_if_unique_id_configured()
        LOGGER.info(
            "Found PitBoss smoker: %s @ %s", discovery_info.name, discovery_info.address
        )
        self.context["title_placeholders"] = {"name": self._device_id}
        return await self.async_step_bluetooth_confirm()

    async def async_step_bluetooth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the Bluetooth confirm step."""
        if user_input is None:
            return self.async_show_form(
                step_id="bluetooth_confirm",
                description_placeholders={"name": self._device_id},
            )
        return await self.async_step_more_info()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the user step."""
        if not user_input:
            return self.async_show_form(
                step_id="user",
                data_schema=probatio.Schema({probatio.Required(CONF_DEVICE_ID): str}),
            )

        # The user typed this value, so clean it up. Real device IDs are
        # uppercase (a prefix and hex digits from the MAC address), and the
        # board search is case-sensitive. Without this step, a value such as "
        # pbl-3b22cd " stops the flow, although the grill is supported.
        self._device_id = user_input[CONF_DEVICE_ID].strip().upper()
        await self.async_set_unique_id(self._device_id.lower())
        self._abort_if_unique_id_configured()
        return await self.async_step_more_info()

    async def async_step_more_info(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the more info step."""
        if user_input is not None and CONF_MODEL in user_input:
            protocol = user_input.get(CONF_PROTOCOL, DEFAULT_PROTOCOL)
            host = user_input.get(CONF_HOST, "").strip()
            if errors := await _validate_local(protocol, host):
                return await self._show_more_info_form(
                    "more_info",
                    model=user_input[CONF_MODEL],
                    password=user_input.get(CONF_PASSWORD, ""),
                    protocol=protocol,
                    host=host,
                    errors=errors,
                )
            return self.async_create_entry(
                title=self._device_id,
                data={
                    CONF_DEVICE_ID: self._device_id,
                    CONF_MODEL: user_input[CONF_MODEL],
                    CONF_PASSWORD: user_input.get(CONF_PASSWORD, ""),
                    CONF_PROTOCOL: protocol,
                    CONF_HOST: host,
                },
            )
        return await self._show_more_info_form("more_info")

    async def _show_more_info_form(
        self,
        step_id: str,
        model: str | probatio.Undefined = probatio.UNDEFINED,
        password: str | probatio.Undefined = probatio.UNDEFINED,
        protocol: str | probatio.Undefined = DEFAULT_PROTOCOL,
        host: str | probatio.Undefined = probatio.UNDEFINED,
        errors: dict[str, str] | None = None,
    ) -> ConfigFlowResult:
        """Show the more_info form."""
        control_board = self._device_id.split("-")[0]
        # Run this in the executor, because the first call reads and parses
        # `grills.json` (approximately 180 kB). On a new installation this is
        # the first call, because no entry has loaded the file into the cache
        # yet. `async_setup_entry` does the same for `get_grill`.
        models = await self.hass.async_add_executor_job(_models_on_board, control_board)
        # Old releases changed the board name for some grills. An entry from
        # one of those releases can contain a model that was never sold with
        # this prefix. `async_setup_entry` finds the model for these entries by
        # name only, so permit the stored model here also. If we do not, one of
        # two problems occurs. For an unknown prefix, the flow stops with
        # `unknown_grill`. For a known prefix, the list does not contain the
        # stored model, and the user can only select a model that uses a
        # different board and data format.
        if isinstance(model, str) and model not in models:
            models = [model, *models]
        if not models:
            return self.async_abort(
                reason="unknown_grill",
                description_placeholders={"control_board": control_board},
            )
        return self.async_show_form(
            step_id=step_id,
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_MODEL, default=model): probatio.In(models),
                    probatio.Optional(CONF_PASSWORD, default=password): str,
                    probatio.Required(CONF_PROTOCOL, default=protocol): SelectSelector(
                        SelectSelectorConfig(
                            options=list(ALL_PROTOCOLS), translation_key="protocol"
                        )
                    ),
                    probatio.Optional(CONF_HOST, default=host): str,
                }
            ),
            errors=errors,
            description_placeholders={"name": self._device_id},
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle a password the grill no longer accepts."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the current password of the grill.

        The field is optional and empty by default, because a user can remove
        the password from the grill. The firmware reads an empty password as no
        password.
        """
        reauth_entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            password = user_input.get(CONF_PASSWORD, "")
            # Check the password before we save it. Without this check, the
            # user sees "Re-authentication was successful" for a wrong
            # password, and then the same repair again.
            if await _password_rejected(self.hass, reauth_entry.data, password):
                errors[CONF_PASSWORD] = "wrong_password"
            else:
                return self.async_update_reload_and_abort(
                    reauth_entry, data_updates={CONF_PASSWORD: password}
                )
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=probatio.Schema(
                {probatio.Optional(CONF_PASSWORD, default=""): str}
            ),
            errors=errors,
            description_placeholders={
                "name": reauth_entry.data.get(CONF_DEVICE_ID, "")
            },
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the reconfigure step."""
        reconfigure_entry = self._get_reconfigure_entry()
        if user_input is not None and CONF_MODEL in user_input:
            await self.async_set_unique_id(self._device_id.lower())
            self._abort_if_unique_id_mismatch()
            protocol = user_input[CONF_PROTOCOL]
            host = user_input.get(CONF_HOST, "").strip()
            # Do not connect to the grill if only the password or the model of
            # a local entry changes. The grill can be off, and the stored
            # address was already checked. Do the check only for a new host, or
            # for a change to the local protocol.
            unchanged_local = (
                protocol == reconfigure_entry.data.get(CONF_PROTOCOL)
                and bool(host)
                and host == reconfigure_entry.data.get(CONF_HOST, "")
            )
            if not unchanged_local and (
                errors := await _validate_local(protocol, host)
            ):
                return await self._show_more_info_form(
                    "reconfigure",
                    model=user_input[CONF_MODEL],
                    password=user_input.get(CONF_PASSWORD, ""),
                    protocol=protocol,
                    host=host,
                    errors=errors,
                )
            return self.async_update_reload_and_abort(
                reconfigure_entry,
                data_updates={
                    CONF_MODEL: user_input[CONF_MODEL],
                    CONF_PASSWORD: user_input.get(CONF_PASSWORD, ""),
                    CONF_PROTOCOL: protocol,
                    CONF_HOST: host,
                },
            )

        self._device_id = reconfigure_entry.data[CONF_DEVICE_ID]
        model = reconfigure_entry.data[CONF_MODEL]
        password = reconfigure_entry.data.get(CONF_PASSWORD, "")
        protocol = reconfigure_entry.data.get(CONF_PROTOCOL, DEFAULT_PROTOCOL)
        host = reconfigure_entry.data.get(CONF_HOST, "")
        return await self._show_more_info_form(
            "reconfigure", model, password, protocol, host
        )


class PitBossOptionsFlow(OptionsFlow):
    """Options for PitBoss.

    This flow exists because the user must enable remote start. Add new options
    to this flow. Do not make a second one.
    """

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the options form and save the result."""
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)
        return self.async_show_form(
            step_id="init",
            data_schema=probatio.Schema(
                {
                    probatio.Required(
                        CONF_ENABLE_REMOTE_START,
                        default=self.config_entry.options.get(
                            CONF_ENABLE_REMOTE_START, False
                        ),
                    ): bool,
                }
            ),
        )
