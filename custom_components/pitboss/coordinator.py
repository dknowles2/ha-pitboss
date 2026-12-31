"""Data update coordinator for PitBoss."""

from math import floor
from time import monotonic

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTemperature
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util.unit_conversion import TemperatureConverter
from pytboss.api import PitBoss
from pytboss.exceptions import (
    GrillUnavailable,
    NotConnectedError,
    RPCError,
    Unauthorized,
    UnsupportedOperation,
)
from pytboss.grills import StateDict

from .const import (
    ACTIVE_SCAN_INTERVAL,
    AUTH_FAILURE_GRACE,
    DEFAULT_PROBE_MIN_TEMP,
    DOMAIN,
    FAILURES_BEFORE_BACKOFF,
    LOGGER,
    MCU_SETTLE_SECONDS,
    STANDBY_SCAN_INTERVAL,
    SYS_INFO_INTERVAL,
)


class PitBossDataUpdateCoordinator(DataUpdateCoordinator[StateDict]):
    """Reads data from the grill and shares it with the entities."""

    config_entry: ConfigEntry
    device_info: DeviceInfo
    api: PitBoss
    firmware_version: str | None = None

    def __init__(
        self,
        hass: HomeAssistant,
        device_info: DeviceInfo,
        api: PitBoss,
        reconnect_on_poll: bool = False,
    ) -> None:
        """Initialize the coordinator.

        Set `reconnect_on_poll` for a transport that cannot connect again by
        itself. The discovery callback connects Bluetooth again, and the
        websocket transport has its own loop. For these two, a poll fails
        immediately when the transport is disconnected.

        The local HTTP transport connects again only when it sends a request.
        If each poll stopped because the transport is disconnected, there would
        be no request. One failed request would then stop the integration until
        a reload.
        """
        super().__init__(
            hass=hass,
            logger=LOGGER,
            name=DOMAIN,
            # Start with the standby interval. The first state corrects it.
            update_interval=STANDBY_SCAN_INTERVAL,
        )
        self.device_info = device_info
        self.api = api
        self._reconnect_on_poll = reconnect_on_poll
        self._api_started = False
        # The latest response to Sys.GetInfo from the control board.
        self.sys_info: dict = {}
        self._sys_info_at = 0.0
        # The time of the last attempt to read the firmware version. The
        # initial value is `None`, not 0.0, because `monotonic()` can be small
        # when the process starts. With 0.0, the first attempt could look like
        # a recent one and be skipped.
        self._firmware_attempted_at: float | None = None
        # `probe_targets` contains the targets that the grill has.
        # `restored_targets` contains the targets that we hold for the grill.
        # See `probe_target` for the reason.
        #
        # `restored_targets` is always in Fahrenheit, as in the grill's own
        # store. These values stay when the grill's unit changes. A target of
        # 74 °C must not become 74 °F after the user changes the unit on the
        # panel.
        self.probe_targets: dict[int, int] = {}
        self.restored_targets: dict[int, int] = {}
        self._targets_seeded = False
        # The unit of the values in `probe_targets`. We use it to convert the
        # values when the unit changes. It is `None` until the first update,
        # because before that time the unit is only our default and does not
        # come from the grill.
        self._targets_unit: str | None = None
        # The setpoint that the user requested. We hold it until the grill
        # confirms it. The value is here, not in the climate entity, because
        # the grill setpoint number controls the same setting. If each entity
        # held its own value, the other entity would show the old setpoint
        # until the settle period ends. `probe_targets` is here for the same
        # reason.
        self._pending_setpoint: float | None = None
        self._pending_setpoint_unit: str | None = None
        self._cancel_setpoint_settle: CALLBACK_TYPE | None = None
        # Number of failed polls in sequence. See `_async_update_data`.
        self._failed_polls = 0
        # The time of the first password rejection since the last good poll.
        # See `_password_rejected`.
        self._rejected_since: float | None = None

    def accepted_setpoints(self, unit: str) -> list[float]:
        """Return the setpoints that the control board accepts, in `unit`.

        The board ignores all other values. Some models have their own Celsius
        list. For the others, we calculate it from the Fahrenheit list with
        `floor((F - 32) / 1.8)`. The boards that convert temperatures use the
        same formula, so the values agree with the panel.
        """
        fahrenheit = self.api.spec.temp_increments or []
        if unit != UnitOfTemperature.CELSIUS:
            return [float(v) for v in fahrenheit]
        if celsius := self.api.spec.celsius_temp_increments:
            return [float(v) for v in celsius]
        return [float(floor((v - 32) / 1.8)) for v in fahrenheit]

    def smoke_mode_temps(self, unit: str) -> list[float]:
        """Return the smoke-mode temperatures declared by the grill, in `unit`."""
        if unit == UnitOfTemperature.CELSIUS:
            if celsius := self.api.spec.smoke_mode_temps_celsius:
                return [float(v) for v in celsius]
            return [
                float(floor((v - 32) / 1.8)) for v in self.api.spec.smoke_mode_temps
            ]
        return [float(v) for v in self.api.spec.smoke_mode_temps]

    @property
    def has_mpc(self) -> bool:
        """Return whether the grill has a meat probe control port."""
        return self.api.spec.has_mpc

    @property
    def grill_unit(self) -> str:
        """Return the unit that the grill uses now.

        If the flag is absent, use Fahrenheit. pytboss uses the same default in
        `_is_fahrenheit` when it rounds setpoints. On most boards, only the
        temperatures frame contains this flag. A state that contains only a
        status frame does not have it. If we used Celsius there, the unit that
        we show and the unit that we send would be different.
        """
        return self._unit_of(self.data or StateDict())

    @staticmethod
    def _unit_of(state: StateDict) -> str:
        """Return the unit of the temperatures in a state frame."""
        if not state.get("isFahrenheit", True):
            return UnitOfTemperature.CELSIUS
        return UnitOfTemperature.FAHRENHEIT

    def grill_setpoint(self) -> float | None:
        """The setpoint of the grill, or the one that the user just requested.

        This shows the requested value until the grill confirms it. The board
        clears its stored status when it sends a command to the MCU. The next
        poll can still contain the old setpoint, and the control would appear
        to go back to it.
        """
        if self._pending_setpoint is not None:
            return self._pending_setpoint
        if (data := self.data) and (temp := data.get("grillSetTemp")) is not None:
            return float(temp)
        return None

    def snap_setpoint(self, temp: float) -> float:
        """Return the nearest setpoint that the control board accepts.

        pytboss does the same calculation. We also do it here so that we hold
        and show the value that the board will report.
        """
        if accepted := self.accepted_setpoints(self.grill_unit):
            return min(accepted, key=lambda value: abs(value - temp))
        return temp

    async def async_set_grill_setpoint(self, temp: float) -> None:
        """Send a setpoint to the grill, and hold it until the grill confirms it."""
        wanted = self.snap_setpoint(temp)
        await self.api.set_grill_temperature(int(wanted))
        self._pending_setpoint = wanted
        self._pending_setpoint_unit = self.grill_unit
        self.async_update_listeners()
        # The MCU reports the change after a few seconds. An immediate refresh
        # would only read the cleared status. If the user sets a second value
        # during the settle period, replace the timer. Do not start a second
        # one.
        self._cancel_pending_setpoint_settle()
        self._cancel_setpoint_settle = async_call_later(
            self.hass, MCU_SETTLE_SECONDS, self._async_confirm_setpoint
        )

    @callback
    def _cancel_pending_setpoint_settle(self) -> None:
        if self._cancel_setpoint_settle is not None:
            self._cancel_setpoint_settle()
            self._cancel_setpoint_settle = None

    async def _async_confirm_setpoint(self, _now) -> None:
        self._cancel_setpoint_settle = None
        await self.async_request_refresh()
        # The pending value applies for one settle period only. If the grill
        # confirmed the value, `_expire_pending_setpoint` has already cleared
        # it. If the grill did not accept the value, show the value that the
        # grill reports.
        if self._pending_setpoint is not None:
            self._pending_setpoint = None
            self.async_update_listeners()

    @callback
    def _expire_pending_setpoint(self) -> None:
        """Clear the requested setpoint when it is no longer necessary.

        There are two cases:

        * The grill reports the requested setpoint. After that, use the grill's
          value, so that a later change on the panel is visible.
        * The grill's unit changed. The number is then wrong. For example, a
          request for 225 °F must not show as 225 °C.
        """
        if self._pending_setpoint is None:
            return
        if self.grill_unit != self._pending_setpoint_unit:
            self._pending_setpoint = None
            return
        reported = (self.data or {}).get("grillSetTemp")
        if reported is not None and float(reported) == self._pending_setpoint:
            self._pending_setpoint = None

    @callback
    def _follow_probe_targets_unit(self) -> None:
        """Convert the probe targets when the grill's unit changes.

        `probe_targets` contains values in the grill's unit, and only a poll
        reads them again. The unit can also change through a pushed update.
        Without this function, the old numbers would stay with the new unit
        until the next poll. For example, a target of 74 °C would become 74 °F.
        A probe at 140 °F would then be above its target, although it is 14 °C
        too low.

        We convert the values and do not delete them, so the target stays on
        the dashboard. The next poll reads the values from the grill again.

        This affects only the probes whose target the board does not report.
        That is most probes on most boards. For the others, `probe_target` uses
        `pNTarget`, which is already in the new unit. `restored_targets` is
        always in Fahrenheit, so it needs no conversion.
        """
        unit = self.grill_unit
        if self._targets_unit is None or not self.probe_targets:
            self._targets_unit = unit
            return
        prev, self._targets_unit = self._targets_unit, unit
        if unit == prev:
            return
        self.probe_targets = {
            probe_number: round(TemperatureConverter.convert(float(target), prev, unit))
            for probe_number, target in self.probe_targets.items()
        }

    @callback
    def async_update_listeners(self) -> None:
        """Update the values that we hold before the entities read them.

        A new state can arrive from a poll, from a push callback, or from
        `async_set_updated_data`. All three call this function, so the work is
        done here.
        """
        self._expire_pending_setpoint()
        self._follow_probe_targets_unit()
        super().async_update_listeners()

    async def async_shutdown(self) -> None:
        """Cancel the settle timer and the refresh timer.

        A late callback would do no harm, because the base class sets
        `_shutdown_requested` and `_async_refresh` then stops. But the timer
        from `async_call_later` would stay active after the entry is unloaded.
        The Home Assistant tests fail when a timer stays active.
        """
        self._cancel_pending_setpoint_settle()
        await super().async_shutdown()

    def probe_target(self, probe_number: int) -> int | None:
        """Return the target of this probe, in the grill's unit.

        There are three possible sources, in this sequence:

        * The target that the board reports (`pNTarget`). It is already in the
          state, so a new target shows immediately.
        * The target that pytboss read from the grill's own store.
        * The target that Home Assistant holds. We keep it across a restart,
          because the grill clears its own store.

        A target at the minimum value means "no target". The board reports this
        value for a probe that has no target. For example, a PBL board reported
        50 °F for probe 1 until a target was set. The value also has no use as
        a real target, because a probe at room temperature is warmer than 50
        °F, and target-reached would always be on. We ignore the value here,
        and not in the sensor, so that the number entity also does not show it.
        """
        target = self._resolve_probe_target(probe_number)
        if target is None or target == self.probe_target_floor:
            return None
        return target

    def _resolve_probe_target(self, probe_number: int) -> int | None:
        reported = (self.data or {}).get(f"p{probe_number}Target")
        if isinstance(reported, (int, float)):
            return int(reported)
        if (target := self.probe_targets.get(probe_number)) is not None:
            return target
        if (held := self.restored_targets.get(probe_number)) is not None:
            return self._from_fahrenheit(held)
        return None

    @property
    def probe_target_floor(self) -> int:
        """Return the value that the board uses for "no target", in the grill's unit.

        This uses the same conversion as `_from_fahrenheit`, so the two results
        are equal. It is public because the probe number must not offer this
        value. `probe_target` ignores the value, so the user could not keep it
        as a target.
        """
        return self._from_fahrenheit(DEFAULT_PROBE_MIN_TEMP)

    def _to_fahrenheit(self, temp: int) -> int:
        """Convert a value from the grill's unit to Fahrenheit."""
        if self.grill_unit == UnitOfTemperature.FAHRENHEIT:
            return temp
        return round(
            TemperatureConverter.convert(
                temp, UnitOfTemperature.CELSIUS, UnitOfTemperature.FAHRENHEIT
            )
        )

    def _from_fahrenheit(self, temp: int) -> int:
        """Convert a value from Fahrenheit to the grill's current unit."""
        if self.grill_unit == UnitOfTemperature.FAHRENHEIT:
            return temp
        return round(
            TemperatureConverter.convert(
                temp, UnitOfTemperature.FAHRENHEIT, UnitOfTemperature.CELSIUS
            )
        )

    async def async_set_probe_target(self, probe_number: int, temp: int) -> None:
        """Set the target of a probe. The value is in the grill's current unit."""
        self.restored_targets[probe_number] = self._to_fahrenheit(temp)
        try:
            await self.api.set_probe_target(probe_number, temp)
        except UnsupportedOperation:
            # The grill is off. Its store does not accept values, and is
            # cleared. Hold the target here, and write it when the grill comes
            # on.
            return
        self.probe_targets[probe_number] = temp

    def note_restored_target(self, probe_number: int, temp: int) -> None:
        """Hold a target that was restored after a restart.

        If the grill does not have a target for this probe, prepare to send the
        targets again. Home Assistant adds the entities after the first
        refresh. If the grill went off and on while Home Assistant was stopped,
        that refresh has already sent an empty set of targets. Without this
        step, the target would show in Home Assistant but would never go to the
        grill.
        """
        self.restored_targets[probe_number] = self._to_fahrenheit(temp)
        if probe_number not in self.probe_targets:
            self._targets_seeded = False

    async def _async_refresh_probe_targets(self, state: StateDict) -> None:
        """Read the targets that the grill has. An error here does not fail the poll."""
        if not state.get("moduleIsOn"):
            self.probe_targets = {}
            self._targets_seeded = False
            return
        try:
            # Make a copy, because we change this dictionary below.
            self.probe_targets = dict(await self.api.get_probe_targets())
            # Record the unit now. Do not let `_follow_probe_targets_unit` find
            # it later. These values are in the unit of the frame that came
            # with them, but `self.data` does not change until this poll
            # returns. That function would see a unit change and convert the
            # values a second time. `state` is the merged frame, so it has the
            # previous flag if the new frame does not contain one.
            self._targets_unit = self._unit_of(state)
        except Exception as ex:  # noqa: BLE001
            self.logger.debug("Could not fetch the probe targets: %s", ex)
            return
        if self._targets_seeded:
            return
        self._targets_seeded = True
        # The grill just came on. Send it the targets that we hold and that it
        # does not have. This is how a target that was set while the grill was
        # off gets to the grill. If the grill already has a target, that target
        # was set elsewhere and we do not replace it.
        for probe_number, held in self.restored_targets.items():
            if probe_number in self.probe_targets:
                continue
            # Convert the value now, because the grill's unit can be different
            # from the unit at the time when the target was set.
            temp = self._from_fahrenheit(held)
            if temp == self.probe_target_floor:
                # This value means "no target". See `probe_target`. Do not
                # write it to the grill.
                continue
            try:
                await self.api.set_probe_target(probe_number, temp)
            except Exception as ex:  # noqa: BLE001
                self.logger.debug("Could not seed a probe target: %s", ex)
            else:
                self.probe_targets[probe_number] = temp

    async def _async_setup(self) -> None:
        """Set up the coordinator.

        Do not read the firmware version here. `_async_poll` runs immediately
        after this and reads it after the ping shows that the grill answers.
        When this function read it, the read came before the ping, with a 30 s
        time limit. On the cloud relay, the socket opens even when the grill is
        off. Each setup then waited for the full 30 s, and the start of Home
        Assistant was delayed by approximately 40 s.
        """
        await self.api.subscribe_state(self._on_state_update)
        await self._start_api()

    async def _async_refresh_firmware_version(self) -> None:
        """Read the firmware version until one read is successful.

        An error here does not fail the poll. The version cannot change without
        a reload, so this function does nothing after the first successful
        read. When setup made the only attempt, one failure removed the
        firmware sensor until a reload.

        The time between attempts is the same as for the diagnostic values.
        Without this limit, a grill that always fails this read would get a
        request on each poll, which is every ten seconds while the grill is on.
        """
        if self.firmware_version is not None:
            return
        now = monotonic()
        if (
            self._firmware_attempted_at is not None
            and now - self._firmware_attempted_at < SYS_INFO_INTERVAL
        ):
            return
        self._firmware_attempted_at = now
        try:
            result = await self.api.get_firmware_version()
            self.firmware_version = result.get("firmwareVersion")
        except Exception as ex:  # noqa: BLE001
            # This value is only for information. An error here must not fail
            # the refresh.
            self.logger.debug("Could not fetch the firmware version: %s", ex)
            return
        if self.firmware_version:
            self._async_publish_firmware_version()

    def _async_publish_firmware_version(self) -> None:
        """Write the firmware version to the device registry.

        The device page reads the version from the registry. If the first read
        is successful, `device_info` supplies the version when Home Assistant
        creates the device. If a later read is successful, the device already
        exists, so we must update the registry. If we did not, the sensor would
        show the version, but the device page would not show it until a reload.
        """
        self.device_info["sw_version"] = self.firmware_version
        registry = dr.async_get(self.hass)
        device = registry.async_get_device(
            identifiers=self.device_info.get("identifiers", set())
        )
        if device is not None:
            registry.async_update_device(device.id, sw_version=self.firmware_version)

    def _merge_state(self, state: StateDict) -> StateDict:
        """Combine a new state frame with the last known state.

        The board answers with two separate frames: status (`sc_11`) and
        temperatures (`sc_12`). It clears the two when it sends a command to
        the MCU. A read at that time returns only one frame, and pytboss omits
        the keys of the other. Without this function, the entities that use
        those keys would become unknown until the next good read.

        Only keys that are absent keep their old value. A key with a null value
        is a real reading, for example from an unplugged probe, and replaces
        the old value.
        """
        # Make a copy. pytboss gives the same StateDict to all subscribers, and
        # changes it later.
        if not self.data:
            return state.copy()
        if not state:
            return self.data
        merged = self.data.copy()
        merged.update(state)
        return merged

    def _apply_poll_interval(self, state: StateDict) -> None:
        """Poll frequently while the grill is on, and less frequently in standby."""
        wanted = (
            ACTIVE_SCAN_INTERVAL if state.get("moduleIsOn") else STANDBY_SCAN_INTERVAL
        )
        if self.update_interval != wanted:
            self.logger.debug("Polling every %s", wanted)
            self.update_interval = wanted

    async def _on_state_update(self, data: StateDict) -> None:
        self.logger.debug("Received data: %s", data)
        merged = self._merge_state(data)
        # Do this for pushed updates also. On Bluetooth, a power change arrives
        # as a pushed update, and the poll interval must change immediately.
        self._apply_poll_interval(merged)
        self.async_set_updated_data(merged)

    async def _start_api(self) -> None:
        try:
            await self.api.start()
            self._api_started = True
        except GrillUnavailable as ex:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="grill_unavailable",
            ) from ex
        except NotConnectedError as ex:
            # The local HTTP transport raises this error when nothing answers.
            # Report a failed poll, not an unexpected error.
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="grill_not_connected",
            ) from ex
        except RPCError as ex:
            # There was an answer, but it was not correct. A device that is not
            # a grill can answer with data that is not JSON. A grill with HTTP
            # authentication (`rpc.auth_file`) can refuse the connection.
            # `Unauthorized` is an `RPCError`, so this handler catches the two
            # cases. Do not start a reauth flow, because this is not the grill
            # password. Treat it as a failed poll.
            self.logger.debug("Grill refused the reconnect: %s", ex)
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="grill_reconnect_refused",
            ) from ex

    async def _async_refresh_sys_info(self) -> None:
        """Refresh the system info of the control board.

        An error here does not fail the poll. The uptime and the free memory
        change slowly, so we do not read them on each poll.
        """
        now = monotonic()
        if self.sys_info and now - self._sys_info_at < SYS_INFO_INTERVAL:
            return
        try:
            self.sys_info = await self.api.config.get_info()
            self._sys_info_at = now
        except Exception as ex:  # noqa: BLE001
            self.logger.debug("Could not fetch the system info: %s", ex)

    async def _async_update_data(self) -> StateDict:
        try:
            state = await self._async_poll()
        except UpdateFailed:
            # Use a longer interval after more than one failure in sequence.
            # The last successful read sets the interval. On the cloud relay,
            # the connection stays open when the grill goes off. Without this
            # step, we would continue to ping the grill every ten seconds.
            #
            # Do not change the interval after only one failure. That is
            # frequently a short problem during a cook, and a lost 10 s poll
            # would become a 60 s gap while the grill is in use. If the grill
            # is off, the next poll also fails and the interval becomes longer
            # then.
            self._failed_polls += 1
            if self._failed_polls >= FAILURES_BEFORE_BACKOFF:
                self._apply_poll_interval(StateDict())
            raise
        self._failed_polls = 0
        self._rejected_since = None
        return state

    def _password_rejected(self) -> Exception:
        """Return the exception to raise for a 401 error from the grill.

        ConfigEntryAuthFailed starts a reauth flow and stops all polls. The
        grill then stays offline until the user enters the password. This is
        correct if the password changed. It is not correct if the error would
        stop by itself.

        Temporary 401 errors are not rare. The key that we send contains the
        grill's uptime. After a grill restarts, it rejects the correct password
        until pytboss reads the uptime again. In issue #463, a user had to
        enter the same correct password approximately each day.

        Thus, a grill that worked before can fail for `AUTH_FAILURE_GRACE`
        seconds before the reauth flow starts. A grill that has not answered a
        poll on this coordinator does not get this time. This occurs after a
        Home Assistant start, a reload or a reauth. The uptime was read a short
        time ago, so an old uptime cannot be the cause, and a retry would not
        correct a wrong password.
        """
        if self.data is None:
            return ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="password_rejected",
            )
        now = monotonic()
        if self._rejected_since is None:
            self._rejected_since = now
        if now - self._rejected_since >= AUTH_FAILURE_GRACE:
            return ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="password_rejected",
            )
        return UpdateFailed(
            translation_domain=DOMAIN,
            translation_key="password_rejected_retrying",
        )

    async def _async_poll(self) -> StateDict:
        if not self._api_started:
            self.logger.debug("Starting API")
            await self._start_api()

        if not self.api.is_connected():
            if not self._reconnect_on_poll:
                # Bluetooth and the websocket transport connect again by
                # themselves. Fail this poll immediately.
                raise UpdateFailed(
                    translation_domain=DOMAIN,
                    translation_key="grill_not_connected",
                )
            # The local HTTP transport connects again only when we send a
            # request, and only a poll does that. `connect()` checks that the
            # grill answers, so the transport is connected if it returns with
            # no error.
            #
            # Do this only for the local protocol. The other two transports
            # control their own connection, and a call from here could conflict
            # with a connection attempt that is in progress. With old versions
            # of pytboss, `connect()` could also start a second receive loop on
            # a websocket. pytboss#572 corrected that.
            self.logger.debug("Reconnecting to the grill")
            await self._start_api()

        try:
            await self.api.ping(timeout=10.0)
        except NotConnectedError as ex:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="grill_not_connected",
            ) from ex
        except TimeoutError as ex:
            # `send_command` raises this error when there is no reply. This is
            # normal for a grill that is off while the socket is still open. If
            # we did not catch it, Home Assistant would report "Timeout
            # fetching pitboss data".
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="grill_did_not_answer",
            ) from ex

        await self._async_refresh_sys_info()
        await self._async_refresh_firmware_version()

        # Always read the current state. Do not use only the pushed updates,
        # because they can stop after the connection is made again.
        try:
            state = self._merge_state(await self.api.get_state())
            self._apply_poll_interval(state)
            await self._async_refresh_probe_targets(state)
            return state
        except NotConnectedError as ex:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="grill_not_connected",
            ) from ex
        except TimeoutError as ex:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="grill_did_not_answer",
            ) from ex
        except Unauthorized as ex:
            # The grill rejected the password. On a grill where `PB.GetState`
            # needs the password, no poll can succeed with a wrong one. We must
            # ask the user for the password, but not after the first 401 error.
            raise self._password_rejected() from ex
        except RPCError as ex:
            self.logger.debug("Grill poll failed: %s", ex)
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="poll_failed",
            ) from ex
