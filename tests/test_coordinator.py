from collections.abc import Generator
from unittest.mock import Mock, patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import UpdateFailed
from pytboss.exceptions import (
    GrillUnavailable,
    NotConnectedError,
    RPCError,
    Unauthorized,
)
from pytboss.grills import StateDict

from custom_components.pitboss.const import (
    ACTIVE_SCAN_INTERVAL,
    AUTH_FAILURE_GRACE,
    STANDBY_SCAN_INTERVAL,
)
from custom_components.pitboss.coordinator import PitBossDataUpdateCoordinator

pytestmark = pytest.mark.parametrize("model", ["PBV4PS2"])


@pytest.fixture
def coordinator(
    hass: HomeAssistant, mock_pitboss: Mock
) -> PitBossDataUpdateCoordinator:
    return PitBossDataUpdateCoordinator(hass, DeviceInfo(), mock_pitboss)


async def test_async_setup_subscribes_and_starts(
    coordinator: PitBossDataUpdateCoordinator, mock_pitboss: Mock
) -> None:
    await coordinator._async_setup()
    mock_pitboss.subscribe_state.assert_awaited_once_with(coordinator._on_state_update)
    mock_pitboss.start.assert_awaited_once()
    assert coordinator._api_started is True


async def test_on_state_update_sets_data(
    coordinator: PitBossDataUpdateCoordinator,
) -> None:
    await coordinator._on_state_update({"grillTemp": 200})
    assert coordinator.data == {"grillTemp": 200}


async def test_start_api_raises_update_failed_on_grill_unavailable(
    coordinator: PitBossDataUpdateCoordinator, mock_pitboss: Mock
) -> None:
    mock_pitboss.start.side_effect = GrillUnavailable("nope")
    with pytest.raises(UpdateFailed):
        await coordinator._start_api()
    assert coordinator._api_started is False


async def test_async_update_data_starts_api_if_not_started(
    coordinator: PitBossDataUpdateCoordinator, mock_pitboss: Mock
) -> None:
    mock_pitboss.is_connected.return_value = True
    mock_pitboss.get_state.return_value = {"grillTemp": 100}
    assert coordinator._api_started is False

    data = await coordinator._async_update_data()

    mock_pitboss.start.assert_awaited_once()
    assert coordinator._api_started is True
    assert data == {"grillTemp": 100}


async def test_async_update_data_raises_when_not_connected(
    coordinator: PitBossDataUpdateCoordinator, mock_pitboss: Mock
) -> None:
    coordinator._api_started = True
    mock_pitboss.is_connected.return_value = False
    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()


async def test_async_update_data_raises_when_ping_not_connected(
    coordinator: PitBossDataUpdateCoordinator, mock_pitboss: Mock
) -> None:
    coordinator._api_started = True
    mock_pitboss.is_connected.return_value = True
    mock_pitboss.ping.side_effect = NotConnectedError("nope")
    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()


async def test_async_update_data_raises_when_get_state_not_connected(
    coordinator: PitBossDataUpdateCoordinator, mock_pitboss: Mock
) -> None:
    coordinator._api_started = True
    mock_pitboss.is_connected.return_value = True
    mock_pitboss.get_state.side_effect = NotConnectedError("nope")
    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()


async def test_async_update_data_raises_on_rpc_error(
    coordinator: PitBossDataUpdateCoordinator, mock_pitboss: Mock
) -> None:
    coordinator._api_started = True
    mock_pitboss.is_connected.return_value = True
    mock_pitboss.get_state.side_effect = RPCError("boom")
    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()


async def test_async_update_data_success(
    coordinator: PitBossDataUpdateCoordinator, mock_pitboss: Mock
) -> None:
    coordinator._api_started = True
    mock_pitboss.is_connected.return_value = True
    mock_pitboss.get_state.return_value = {"grillTemp": 225}
    data = await coordinator._async_update_data()
    mock_pitboss.ping.assert_awaited_once_with(timeout=10.0)
    assert data == {"grillTemp": 225}


async def test_async_update_data_keeps_fields_missing_from_a_partial_frame(
    coordinator: PitBossDataUpdateCoordinator, mock_pitboss: Mock
) -> None:
    """A read that returns only one frame keeps the values of the other."""
    coordinator._api_started = True
    mock_pitboss.is_connected.return_value = True

    mock_pitboss.get_state.return_value = {"grillTemp": 225, "moduleIsOn": True}
    coordinator.async_set_updated_data(await coordinator._async_update_data())

    # This time, only the status frame came back.
    mock_pitboss.get_state.return_value = {"moduleIsOn": False}
    data = await coordinator._async_update_data()
    assert data == {"grillTemp": 225, "moduleIsOn": False}


async def test_async_update_data_lets_null_readings_through(
    coordinator: PitBossDataUpdateCoordinator, mock_pitboss: Mock
) -> None:
    """A key with a null value is a real reading, not a missing frame."""
    coordinator._api_started = True
    mock_pitboss.is_connected.return_value = True

    mock_pitboss.get_state.return_value = {"p1Temp": 70}
    coordinator.async_set_updated_data(await coordinator._async_update_data())

    # The probe was unplugged. pytboss reports the key as None.
    mock_pitboss.get_state.return_value = {"p1Temp": None}
    data = await coordinator._async_update_data()
    assert data == {"p1Temp": None}


async def test_on_state_update_merges_onto_previous_data(
    coordinator: PitBossDataUpdateCoordinator,
) -> None:
    """Pushed updates are also merged, and the coordinator stores a copy."""
    pushed: StateDict = {"grillTemp": 225, "moduleIsOn": True}
    await coordinator._on_state_update(pushed)
    assert coordinator.data is not pushed

    await coordinator._on_state_update({"moduleIsOn": False})
    assert coordinator.data == {"grillTemp": 225, "moduleIsOn": False}


async def test_a_poll_reconnects_a_transport_with_no_reconnect_of_its_own(
    hass: HomeAssistant, mock_pitboss: Mock
) -> None:
    """A poll connects the local HTTP transport again.

    The transport is disconnected after a failed request, and only a new
    request connects it again. Before the correction, each poll stopped because
    the transport was disconnected. One failure then stopped the integration
    until a reload.
    """
    coordinator = PitBossDataUpdateCoordinator(
        hass, DeviceInfo(), mock_pitboss, reconnect_on_poll=True
    )
    coordinator._api_started = True
    mock_pitboss.is_connected.return_value = False
    mock_pitboss.start.side_effect = lambda: setattr(
        mock_pitboss.is_connected, "return_value", True
    )
    mock_pitboss.get_state.return_value = {"grillTemp": 225}

    data = await coordinator._async_update_data()

    mock_pitboss.start.assert_awaited_once()
    assert data == {"grillTemp": 225}


@pytest.mark.parametrize(
    "raised",
    [
        # There are three cases: nothing answers, a grill with HTTP
        # authentication refuses the connection, or a device answers with data
        # that is not JSON. `HttpConnection.connect()` can raise all of them. A
        # reauth flow cannot correct them.
        NotConnectedError("still nothing there"),
        Unauthorized("Unauthorized", 401),
        RPCError("Expected a JSON object, got str"),
    ],
)
async def test_a_failed_reconnect_is_a_failed_cycle_not_a_crash(
    hass: HomeAssistant, mock_pitboss: Mock, raised: Exception
) -> None:
    """Each error from `connect()` gives a failed poll, not an unexpected error."""
    coordinator = PitBossDataUpdateCoordinator(
        hass, DeviceInfo(), mock_pitboss, reconnect_on_poll=True
    )
    coordinator._api_started = True
    mock_pitboss.is_connected.return_value = False
    mock_pitboss.start.side_effect = raised

    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()


async def test_transports_that_reconnect_themselves_still_fail_fast(
    coordinator: PitBossDataUpdateCoordinator, mock_pitboss: Mock
) -> None:
    """Without `reconnect_on_poll`, a poll does not call `connect()`.

    The discovery callback connects Bluetooth again, and the websocket has its
    own loop. With old versions of pytboss, a call from here could start a
    second receive loop on the websocket.
    """
    coordinator._api_started = True
    mock_pitboss.is_connected.return_value = False

    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()
    mock_pitboss.start.assert_not_awaited()


async def test_a_ping_timeout_is_reported_as_a_failed_update(
    coordinator: PitBossDataUpdateCoordinator, mock_pitboss: Mock
) -> None:
    """A `TimeoutError` from `send_command` gives a failed poll.

    This error is normal for a grill that is off while the socket is still
    open. Home Assistant must not report it as an unexpected error.
    """
    coordinator._api_started = True
    mock_pitboss.is_connected.return_value = True
    mock_pitboss.ping.side_effect = TimeoutError()

    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()


async def test_repeated_failures_back_the_poll_interval_off(
    coordinator: PitBossDataUpdateCoordinator, mock_pitboss: Mock
) -> None:
    """Two failures in sequence change the poll interval to the standby interval.

    The last good poll sets the interval. On the cloud relay, the socket stays
    open when the grill goes off, and we would continue to ping it every ten
    seconds. One failure does not change the interval. It is frequently a short
    problem during a cook, and a lost 10 s poll would become a 60 s gap.
    """
    coordinator._api_started = True
    mock_pitboss.is_connected.return_value = True
    coordinator._apply_poll_interval(StateDict(moduleIsOn=True))
    assert coordinator.update_interval == ACTIVE_SCAN_INTERVAL

    mock_pitboss.ping.side_effect = TimeoutError()
    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()
    assert coordinator.update_interval == ACTIVE_SCAN_INTERVAL

    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()
    assert coordinator.update_interval == STANDBY_SCAN_INTERVAL


async def test_a_success_resets_the_failure_pattern(
    coordinator: PitBossDataUpdateCoordinator, mock_pitboss: Mock
) -> None:
    """Separate failures do not change the poll interval.

    Only failures in sequence count. A good poll between them shows that the
    grill is there.
    """
    coordinator._api_started = True
    mock_pitboss.is_connected.return_value = True
    coordinator._apply_poll_interval(StateDict(moduleIsOn=True))

    mock_pitboss.ping.side_effect = TimeoutError()
    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()
    assert coordinator.update_interval == ACTIVE_SCAN_INTERVAL

    mock_pitboss.ping.side_effect = None
    mock_pitboss.get_state.return_value = StateDict(moduleIsOn=True)
    await coordinator._async_update_data()

    mock_pitboss.ping.side_effect = TimeoutError()
    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()
    assert coordinator.update_interval == ACTIVE_SCAN_INTERVAL


async def test_a_restored_target_is_seeded_in_the_grills_current_unit(
    coordinator: PitBossDataUpdateCoordinator, mock_pitboss: Mock
) -> None:
    """A target from a Celsius grill is correct after a change to Fahrenheit.

    We hold the target in Fahrenheit, as the grill's own store does. A target
    of 74 °C must go to the grill as 165 °F, not as 74 °F.
    """
    coordinator.async_set_updated_data(StateDict(isFahrenheit=False))
    coordinator.note_restored_target(2, 74)

    # The user changes the panel to Fahrenheit before the grill is lit.
    coordinator.async_set_updated_data(StateDict(isFahrenheit=True))
    assert coordinator.probe_target(2) == 165

    coordinator._api_started = True
    mock_pitboss.is_connected.return_value = True
    mock_pitboss.get_state.return_value = StateDict(moduleIsOn=True, isFahrenheit=True)
    await coordinator._async_update_data()
    mock_pitboss.set_probe_target.assert_awaited_once_with(2, 165)


async def test_a_target_at_the_minimum_is_no_target(
    coordinator: PitBossDataUpdateCoordinator,
) -> None:
    """The board's minimum value means "no target".

    A PBL board reported 50 °F for probe 1 until a target was set. Before the
    correction, target-reached was on for each probe warmer than 50 °F, so it
    came on when the user plugged a probe into a cold grill.
    """
    coordinator.async_set_updated_data(StateDict(isFahrenheit=True, p1Target=50))
    assert coordinator.probe_target(1) is None

    coordinator.async_set_updated_data(StateDict(isFahrenheit=True, p1Target=145))
    assert coordinator.probe_target(1) == 145


async def test_the_minimum_is_recognised_in_celsius_too(
    coordinator: PitBossDataUpdateCoordinator,
) -> None:
    """50 °F is 10 °C, and the board reports the value in its own unit."""
    coordinator.async_set_updated_data(StateDict(isFahrenheit=False, p1Target=10))
    assert coordinator.probe_target(1) is None

    coordinator.async_set_updated_data(StateDict(isFahrenheit=False, p1Target=62))
    assert coordinator.probe_target(1) == 62


async def test_the_minimum_is_dropped_from_every_source(
    coordinator: PitBossDataUpdateCoordinator,
) -> None:
    """The rule also applies to values that we hold or restore."""
    coordinator.async_set_updated_data(StateDict(isFahrenheit=True))
    coordinator.probe_targets[2] = 50
    assert coordinator.probe_target(2) is None

    coordinator.probe_targets.clear()
    coordinator.note_restored_target(3, 50)
    assert coordinator.probe_target(3) is None


async def test_a_restored_minimum_is_not_seeded_to_the_grill(
    coordinator: PitBossDataUpdateCoordinator, mock_pitboss: Mock
) -> None:
    """Do not write the "no target" value to the grill."""
    coordinator.async_set_updated_data(StateDict(isFahrenheit=True))
    coordinator.note_restored_target(2, 50)
    coordinator.note_restored_target(3, 165)

    coordinator._api_started = True
    mock_pitboss.is_connected.return_value = True
    mock_pitboss.get_state.return_value = StateDict(moduleIsOn=True, isFahrenheit=True)
    await coordinator._async_update_data()

    mock_pitboss.set_probe_target.assert_awaited_once_with(3, 165)


async def test_held_probe_targets_follow_a_unit_flip(
    coordinator: PitBossDataUpdateCoordinator, mock_pitboss: Mock
) -> None:
    """A unit change in a pushed update converts the probe targets.

    Only a poll reads `probe_targets` again. Before the correction, the old
    numbers stayed with the new unit until the next poll. A target of 74 °C
    became 74 °F. A probe at 140 °F was then above its target, although it was
    14 °C too low. This affects only probes whose target the board does not
    report, so the test uses probe 2 without `p2Target`.
    """
    coordinator.async_set_updated_data(StateDict(isFahrenheit=False, moduleIsOn=True))
    coordinator.probe_targets[2] = 74

    coordinator.async_set_updated_data(StateDict(isFahrenheit=True, moduleIsOn=True))
    assert coordinator.probe_target(2) == 165

    # Change the unit back, as a user does after a mistake.
    coordinator.async_set_updated_data(StateDict(isFahrenheit=False, moduleIsOn=True))
    assert coordinator.probe_target(2) == 74


async def test_a_unit_flip_arriving_by_poll(
    coordinator: PitBossDataUpdateCoordinator, mock_pitboss: Mock
) -> None:
    """The poll reads the targets again, and they are already in the new unit."""
    coordinator._api_started = True
    mock_pitboss.is_connected.return_value = True

    mock_pitboss.get_state.return_value = StateDict(moduleIsOn=True, isFahrenheit=True)
    mock_pitboss.get_probe_targets.return_value = {3: 165}
    await coordinator.async_refresh()
    assert coordinator.probe_target(3) == 165

    mock_pitboss.get_state.return_value = StateDict(moduleIsOn=True, isFahrenheit=False)
    mock_pitboss.get_probe_targets.return_value = {3: 74}
    await coordinator.async_refresh()

    assert coordinator.probe_target(3) == 74


@pytest.fixture
def clock() -> Generator[list[float]]:
    """Replace `monotonic` in the coordinator. Set `clock[0]` to change the time."""
    now = [1000.0]
    with patch(
        "custom_components.pitboss.coordinator.monotonic", side_effect=lambda: now[0]
    ):
        yield now


@pytest.fixture
def working(
    coordinator: PitBossDataUpdateCoordinator, mock_pitboss: Mock
) -> PitBossDataUpdateCoordinator:
    """Return a coordinator that has already had a good poll."""
    coordinator._api_started = True
    mock_pitboss.is_connected.return_value = True
    coordinator.async_set_updated_data(StateDict(moduleIsOn=True))
    return coordinator


async def test_a_first_401_on_a_working_grill_is_a_failed_cycle(
    working: PitBossDataUpdateCoordinator, mock_pitboss: Mock, clock: list[float]
) -> None:
    """Short password rejections after a restart do not start a reauth flow.

    pytboss makes the key from the grill's uptime and keeps that uptime for
    some time. After a restart, the uptime is wrong until pytboss reads it
    again. A reauth flow stops all polls, so a grill that worked stayed offline
    until the user entered the same password (#463).
    """
    mock_pitboss.get_state.side_effect = Unauthorized("Unauthorized", 401)

    with pytest.raises(UpdateFailed):
        await working._async_update_data()
    clock[0] += AUTH_FAILURE_GRACE - 1
    with pytest.raises(UpdateFailed):
        await working._async_update_data()


async def test_a_401_that_outlasts_the_grace_asks_for_the_password(
    working: PitBossDataUpdateCoordinator, mock_pitboss: Mock, clock: list[float]
) -> None:
    mock_pitboss.get_state.side_effect = Unauthorized("Unauthorized", 401)

    with pytest.raises(UpdateFailed):
        await working._async_update_data()
    clock[0] += AUTH_FAILURE_GRACE
    with pytest.raises(ConfigEntryAuthFailed):
        await working._async_update_data()


async def test_a_good_poll_restarts_the_grace(
    working: PitBossDataUpdateCoordinator, mock_pitboss: Mock, clock: list[float]
) -> None:
    """A good poll between two rejections starts the time again."""
    rejected = Unauthorized("Unauthorized", 401)
    mock_pitboss.get_state.side_effect = rejected
    with pytest.raises(UpdateFailed):
        await working._async_update_data()

    clock[0] += AUTH_FAILURE_GRACE / 2
    mock_pitboss.get_state.side_effect = None
    mock_pitboss.get_state.return_value = StateDict(moduleIsOn=True)
    await working._async_update_data()

    clock[0] += AUTH_FAILURE_GRACE / 2
    mock_pitboss.get_state.side_effect = rejected
    with pytest.raises(UpdateFailed):
        await working._async_update_data()


async def test_a_401_before_any_good_poll_asks_at_once(
    coordinator: PitBossDataUpdateCoordinator, mock_pitboss: Mock
) -> None:
    """A grill that never answered this coordinator gets no extra time.

    Its uptime was read a short time ago, so an old uptime cannot be the cause.
    Also, a failed first refresh makes a new coordinator, and the time would
    start again without end.
    """
    coordinator._api_started = True
    mock_pitboss.is_connected.return_value = True
    mock_pitboss.get_state.side_effect = Unauthorized("Unauthorized", 401)

    with pytest.raises(ConfigEntryAuthFailed):
        await coordinator._async_update_data()
