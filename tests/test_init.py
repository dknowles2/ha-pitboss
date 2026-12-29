from collections.abc import Awaitable, Callable
from unittest.mock import AsyncMock, Mock, patch

import pytest
from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    CONF_DEVICE_ID,
    CONF_HOST,
    CONF_MODEL,
    CONF_PASSWORD,
    CONF_PROTOCOL,
    STATE_OFF,
    STATE_UNAVAILABLE,
)
from homeassistant.core import HomeAssistant
from pytboss.exceptions import (
    GrillUnavailable,
    NotConnectedError,
    RPCError,
    Unauthorized,
)
from pytest_homeassistant.common import MockConfigEntry

from custom_components.pitboss.const import (
    ACTIVE_SCAN_INTERVAL,
    CONF_ENABLE_REMOTE_START,
    DOMAIN,
    PROTOCOL_BLE,
    PROTOCOL_LOCAL,
    PROTOCOL_SOCKET,
    PROTOCOL_WSS,
    STANDBY_SCAN_INTERVAL,
)
from custom_components.pitboss.coordinator import PitBossDataUpdateCoordinator

pytestmark = pytest.mark.parametrize("model", ["PBV4PS2"])


async def test_setup_entry_unknown_protocol_errors(
    hass: HomeAssistant, mock_wss_conn: Mock, mock_pitboss: Mock
) -> None:
    entry = MockConfigEntry(
        title="title",
        domain=DOMAIN,
        data={
            CONF_DEVICE_ID: "mygrill",
            CONF_MODEL: "PBV4PS2",
            CONF_PASSWORD: "asdfasdf",
            CONF_PROTOCOL: "bogus",
        },
        unique_id="mygrillid",
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR


async def test_setup_entry_unavailable_grill_loads_with_unavailable_entities(
    hass: HomeAssistant, mock_wss_conn: Mock, mock_pitboss: Mock
) -> None:
    """Setup finishes when the grill is off, and does not try again and again."""
    mock_pitboss.start.side_effect = GrillUnavailable("nope")
    mock_pitboss.is_connected.return_value = False
    entry = MockConfigEntry(
        title="title",
        domain=DOMAIN,
        data={
            CONF_DEVICE_ID: "mygrill",
            CONF_MODEL: "PBV4PS2",
            CONF_PASSWORD: "asdfasdf",
            CONF_PROTOCOL: PROTOCOL_WSS,
        },
        unique_id="mygrillid",
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    mock_wss_conn.disconnect.assert_not_awaited()
    mock_pitboss.stop.assert_not_awaited()
    # The entities are unavailable, and Connectivity shows disconnected.
    climate_state = hass.states.get("climate.mygrill_grill_temperature")
    assert climate_state is not None
    assert climate_state.state == STATE_UNAVAILABLE
    connectivity_state = hass.states.get("binary_sensor.mygrill_connectivity")
    assert connectivity_state is not None
    assert connectivity_state.state == STATE_OFF

    # After the grill comes on, a poll makes the entities available.
    mock_pitboss.start.side_effect = None
    mock_pitboss.is_connected.return_value = True
    mock_pitboss.get_state.return_value = {
        "moduleIsOn": True,
        "grillTemp": 225,
        "grillSetTemp": 225,
        "isFahrenheit": True,
    }
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    climate_state = hass.states.get("climate.mygrill_grill_temperature")
    assert climate_state is not None
    assert climate_state.state == "heat"
    connectivity_state = hass.states.get("binary_sensor.mygrill_connectivity")
    assert connectivity_state is not None
    assert connectivity_state.state == "on"


async def test_setup_with_the_grill_off_does_not_wait_on_the_firmware(
    hass: HomeAssistant, mock_wss_conn: Mock, mock_pitboss: Mock
) -> None:
    """The ping must come before all slower requests.

    On the cloud relay, the socket opens when the grill is off, and only a
    command timeout shows that. Before the correction, setup read the firmware
    version first, with a 30 s time limit. The 10 s ping came after that, so
    the start of Home Assistant was delayed by approximately 40 s.
    """
    mock_pitboss.ping.side_effect = TimeoutError
    entry = MockConfigEntry(
        title="title",
        domain=DOMAIN,
        data={
            CONF_DEVICE_ID: "mygrill",
            CONF_MODEL: "PBV4PS2",
            CONF_PASSWORD: "asdfasdf",
            CONF_PROTOCOL: PROTOCOL_WSS,
        },
        unique_id="mygrillid",
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    mock_pitboss.ping.assert_awaited_once()
    mock_pitboss.get_firmware_version.assert_not_awaited()


async def test_setup_passes_the_advertised_control_board(
    hass: HomeAssistant, mock_wss_conn: Mock, mock_pitboss_cls: Mock
) -> None:
    """Setup uses the prefix of the device ID to find the control board.

    Some models were sold with two generations of board. With the name only,
    pytboss returns the board that the vendor listed most recently. That is
    wrong for each grill that has the older board.
    """
    mock_pitboss_cls.return_value.get_state.return_value = {}
    entry = MockConfigEntry(
        title="title",
        domain=DOMAIN,
        data={
            CONF_DEVICE_ID: "PBL-AABBCC",
            CONF_MODEL: "PBV4PS2",
            CONF_PASSWORD: "asdfasdf",
            CONF_PROTOCOL: PROTOCOL_WSS,
        },
        unique_id="pbl-aabbcc",
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert mock_pitboss_cls.call_args.kwargs["control_board"] == "PBL"


async def test_setup_falls_back_when_the_board_has_no_such_model(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss_cls: Mock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Setup uses the name only, when the model was never sold with the prefix.

    Old releases of this repo changed the board name for some grills, so such
    entries exist. All earlier releases found their model by name only.
    """
    entry = await mock_add_config_entry()  # device id "mygrill"

    assert entry.state is ConfigEntryState.LOADED
    assert mock_pitboss_cls.call_args.kwargs["control_board"] is None
    assert "has no variant on control board mygrill" in caplog.text


async def test_setup_entry_ble_connects_and_forwards_platforms(
    hass: HomeAssistant, mock_pitboss: Mock
) -> None:
    with patch("pytboss.ble.BleConnection", autospec=True) as mock_ble_cls:
        mock_ble_conn = mock_ble_cls.return_value
        mock_ble_conn.is_connected.return_value = True
        mock_pitboss.get_state.return_value = {}

        entry = MockConfigEntry(
            title="title",
            domain=DOMAIN,
            data={
                CONF_DEVICE_ID: "mygrill",
                CONF_MODEL: "PBV4PS2",
                CONF_PASSWORD: "asdfasdf",
                CONF_PROTOCOL: PROTOCOL_BLE,
            },
            unique_id="mygrillid",
        )
        entry.add_to_hass(hass)
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED


async def test_setup_entry_local_connects_and_forwards_platforms(
    hass: HomeAssistant, mock_pitboss: Mock
) -> None:
    """The local protocol uses an HttpConnection with the shared session."""
    with patch("pytboss.http.HttpConnection", autospec=True) as mock_http_cls:
        mock_pitboss.get_state.return_value = {}

        entry = MockConfigEntry(
            title="title",
            domain=DOMAIN,
            data={
                CONF_DEVICE_ID: "PBL-ABC123",
                CONF_MODEL: "PBV4PS2",
                CONF_PASSWORD: "asdfasdf",
                CONF_PROTOCOL: PROTOCOL_LOCAL,
                CONF_HOST: "192.168.1.50",
            },
            unique_id="pbl-abc123",
        )
        entry.add_to_hass(hass)
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert mock_http_cls.call_args.args == ("192.168.1.50",)
    # This is the shared Home Assistant session, so disconnect() must not close
    # it.
    assert mock_http_cls.call_args.kwargs["session"] is not None


async def test_setup_entry_ble_offline_loads_and_reconnects_on_advertisement(
    hass: HomeAssistant, mock_pitboss: Mock
) -> None:
    """Setup finishes when a BLE grill is off. It connects when it advertises."""
    registered_callbacks: list[bluetooth.BluetoothCallback] = []

    def capture_callback(_hass, cb, _matcher, _mode):
        registered_callbacks.append(cb)
        return lambda: None

    with (
        patch("pytboss.ble.BleConnection", autospec=True) as mock_ble_cls,
        patch(
            "homeassistant.components.bluetooth.async_register_callback",
            side_effect=capture_callback,
        ),
    ):
        mock_ble_conn = mock_ble_cls.return_value
        mock_ble_conn.is_connected.return_value = False
        mock_pitboss.is_connected.return_value = False

        entry = MockConfigEntry(
            title="title",
            domain=DOMAIN,
            data={
                CONF_DEVICE_ID: "mygrill",
                CONF_MODEL: "PBV4PS2",
                CONF_PASSWORD: "asdfasdf",
                CONF_PROTOCOL: PROTOCOL_BLE,
            },
            unique_id="mygrillid",
        )
        entry.add_to_hass(hass)
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        assert entry.state is ConfigEntryState.LOADED
        assert len(registered_callbacks) == 1
        climate_state = hass.states.get("climate.mygrill_grill_temperature")
        assert climate_state is not None
        assert climate_state.state == STATE_UNAVAILABLE

        # Simulate a grill that comes on and advertises over Bluetooth.
        async def connect_side_effect(_device):
            mock_ble_conn.is_connected.return_value = True
            mock_pitboss.is_connected.return_value = True

        mock_ble_conn.reset_device = AsyncMock(side_effect=connect_side_effect)
        mock_pitboss.get_state.return_value = {
            "moduleIsOn": True,
            "grillTemp": 225,
            "grillSetTemp": 225,
            "isFahrenheit": True,
        }
        service_info = Mock()
        service_info.device = Mock()
        registered_callbacks[0](service_info, bluetooth.BluetoothChange.ADVERTISEMENT)
        await hass.async_block_till_done()

    mock_ble_conn.reset_device.assert_awaited_once_with(service_info.device)
    climate_state = hass.states.get("climate.mygrill_grill_temperature")
    assert climate_state is not None
    assert climate_state.state == "heat"


async def test_setup_entry_ble_without_adapter_raises_not_ready(
    hass: HomeAssistant, mock_pitboss: Mock
) -> None:
    """A missing Bluetooth adapter is a real fault, so setup tries again."""
    with patch(
        "homeassistant.components.bluetooth.async_scanner_count",
        return_value=0,
    ):
        entry = MockConfigEntry(
            title="title",
            domain=DOMAIN,
            data={
                CONF_DEVICE_ID: "mygrill",
                CONF_MODEL: "PBV4PS2",
                CONF_PASSWORD: "asdfasdf",
                CONF_PROTOCOL: PROTOCOL_BLE,
            },
            unique_id="mygrillid",
        )
        entry.add_to_hass(hass)
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_setup_entry_local_offline_loads_with_unavailable_entities(
    hass: HomeAssistant, mock_pitboss: Mock
) -> None:
    """Setup finishes when a local HTTP grill is off, and a poll tries again."""
    with patch("pytboss.http.HttpConnection", autospec=True):
        mock_pitboss.start.side_effect = NotConnectedError("no answer")
        mock_pitboss.is_connected.return_value = False

        entry = MockConfigEntry(
            title="title",
            domain=DOMAIN,
            data={
                CONF_DEVICE_ID: "PBL-ABC123",
                CONF_MODEL: "PBV4PS2",
                CONF_PASSWORD: "asdfasdf",
                CONF_PROTOCOL: PROTOCOL_LOCAL,
                CONF_HOST: "192.168.1.50",
            },
            unique_id="pbl-abc123",
        )
        entry.add_to_hass(hass)
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    climate_state = hass.states.get("climate.pbl_abc123_grill_temperature")
    assert climate_state is not None
    assert climate_state.state == STATE_UNAVAILABLE


async def test_changing_a_live_option_does_not_reload_the_entry(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    """A change to an option does not reload the entry.

    The code reads each option when it uses it. On Bluetooth, a reload must
    wait until the grill advertises again. If the grill is asleep, all entities
    would be unavailable until it wakes up.
    """
    entry = await mock_add_config_entry()
    coordinator_before = hass.data[DOMAIN][entry.entry_id]

    hass.config_entries.async_update_entry(
        entry, options={CONF_ENABLE_REMOTE_START: True}
    )
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert hass.data[DOMAIN][entry.entry_id] is coordinator_before


async def test_unload_entry_stops_api(
    hass: HomeAssistant, mock_wss_conn: Mock, mock_pitboss: Mock
) -> None:
    mock_pitboss.get_state.return_value = {}
    entry = MockConfigEntry(
        title="title",
        domain=DOMAIN,
        data={
            CONF_DEVICE_ID: "mygrill",
            CONF_MODEL: "PBV4PS2",
            CONF_PASSWORD: "asdfasdf",
            CONF_PROTOCOL: PROTOCOL_WSS,
        },
        unique_id="mygrillid",
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert entry.entry_id not in hass.data.get(DOMAIN, {})
    mock_pitboss.stop.assert_awaited_once()


async def test_setup_entry_releases_transport_on_unexpected_error(
    hass: HomeAssistant, mock_wss_conn: Mock, mock_pitboss: Mock
) -> None:
    """Each failure of the first refresh releases the transport."""
    entry = MockConfigEntry(
        title="title",
        domain=DOMAIN,
        data={
            CONF_DEVICE_ID: "mygrill",
            CONF_MODEL: "PBV4PS2",
            CONF_PASSWORD: "asdfasdf",
            CONF_PROTOCOL: PROTOCOL_WSS,
        },
        unique_id="mygrillid",
    )
    entry.add_to_hass(hass)
    with patch.object(
        PitBossDataUpdateCoordinator,
        "async_config_entry_first_refresh",
        side_effect=RuntimeError("boom"),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_ERROR
    mock_wss_conn.disconnect.assert_awaited_once()
    mock_pitboss.stop.assert_awaited_once()
    assert entry.entry_id not in hass.data.get(DOMAIN, {})


async def test_a_rejected_password_asks_for_a_new_one(
    hass: HomeAssistant, mock_pitboss: Mock, mock_wss_conn: Mock
) -> None:
    """A wrong password starts a reauth flow.

    A retry cannot correct a wrong password. On a transport where `PB.GetState`
    needs the password, no poll can succeed.
    """
    mock_pitboss.get_state.side_effect = Unauthorized("Unauthorized", 401)

    entry = MockConfigEntry(
        title="title",
        domain=DOMAIN,
        data={
            CONF_DEVICE_ID: "mygrill",
            CONF_MODEL: "PBV4PS2",
            CONF_PASSWORD: "wrongpassword",
            CONF_PROTOCOL: PROTOCOL_WSS,
        },
        unique_id="mygrillid",
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert [f["context"]["source"] for f in flows] == ["reauth"]


async def test_other_rpc_errors_do_not_ask_for_a_password(
    hass: HomeAssistant, mock_pitboss: Mock, mock_wss_conn: Mock
) -> None:
    """Only a 401 error means that the password is wrong."""
    mock_pitboss.get_state.side_effect = RPCError("something else", -1)

    entry = MockConfigEntry(
        title="title",
        domain=DOMAIN,
        data={
            CONF_DEVICE_ID: "mygrill",
            CONF_MODEL: "PBV4PS2",
            CONF_PASSWORD: "asdfasdf",
            CONF_PROTOCOL: PROTOCOL_WSS,
        },
        unique_id="mygrillid",
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert hass.config_entries.flow.async_progress() == []


async def test_the_poll_interval_follows_the_grill(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    """Poll frequently while the grill is on, and less frequently in standby."""
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    assert coordinator.update_interval == STANDBY_SCAN_INTERVAL

    await coordinator._on_state_update({"moduleIsOn": True})
    await hass.async_block_till_done()
    assert coordinator.update_interval == ACTIVE_SCAN_INTERVAL

    await coordinator._on_state_update({"moduleIsOn": False})
    await hass.async_block_till_done()
    assert coordinator.update_interval == STANDBY_SCAN_INTERVAL


async def test_a_partial_frame_does_not_change_the_interval(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    """A frame without `moduleIsOn` does not mean that the grill is off.

    The board answers with two frames and clears them separately. The poll
    interval must depend on the merged state, not on one frame.
    """
    entry = await mock_add_config_entry()
    coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    await coordinator._on_state_update({"moduleIsOn": True, "grillTemp": 100})
    assert coordinator.update_interval == ACTIVE_SCAN_INTERVAL

    await coordinator._on_state_update({"grillTemp": 105})

    assert coordinator.update_interval == ACTIVE_SCAN_INTERVAL


async def test_setup_fails_permanently_for_a_model_not_in_the_catalogue(
    hass: HomeAssistant,
    model: str,
) -> None:
    """Setup stops for an unknown model, and does not try again.

    Setup first uses the prefix and the name, and then the name only. If the
    two searches fail, the model is unknown and a retry cannot help. The user
    must reconfigure the entry.
    """
    entry = MockConfigEntry(
        title="title",
        domain=DOMAIN,
        data={
            CONF_DEVICE_ID: "mygrill",
            CONF_MODEL: "NO-SUCH-MODEL",
            CONF_PASSWORD: "asdfasdf",
            CONF_PROTOCOL: PROTOCOL_WSS,
        },
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_ERROR


async def test_setup_entry_socket_connects_and_forwards_platforms(
    hass: HomeAssistant, mock_pitboss: Mock
) -> None:
    """The socket protocol uses SocketConnection and reconnects on poll."""
    with patch("pytboss.socket.SocketConnection", autospec=True) as mock_sock_cls:
        mock_pitboss.get_state.return_value = {}

        entry = MockConfigEntry(
            title="title",
            domain=DOMAIN,
            data={
                CONF_DEVICE_ID: "PBL-ABC123",
                CONF_MODEL: "PBV4PS2",
                CONF_PASSWORD: "asdfasdf",
                CONF_PROTOCOL: PROTOCOL_SOCKET,
                CONF_HOST: "192.168.1.50:8082",
            },
            unique_id="pbl-abc123",
        )
        entry.add_to_hass(hass)
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        assert entry.state is ConfigEntryState.LOADED
        mock_sock_cls.assert_called_once_with("192.168.1.50", 8082, loop=hass.loop)
        assert mock_pitboss.start.await_count == 1

        # Simulate a dropped TCP connection: the next poll re-establishes it.
        mock_pitboss.is_connected.return_value = False
        coordinator: PitBossDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
        await coordinator.async_refresh()
        assert mock_pitboss.start.await_count == 2


async def test_setup_entry_socket_uses_default_port(
    hass: HomeAssistant, mock_pitboss: Mock
) -> None:
    """A socket host without :port defaults to port 8081."""
    with patch("pytboss.socket.SocketConnection", autospec=True) as mock_sock_cls:
        mock_pitboss.get_state.return_value = {}

        entry = MockConfigEntry(
            title="title",
            domain=DOMAIN,
            data={
                CONF_DEVICE_ID: "PBL-ABC123",
                CONF_MODEL: "PBV4PS2",
                CONF_PASSWORD: "",
                CONF_PROTOCOL: PROTOCOL_SOCKET,
                CONF_HOST: "192.168.1.50",
            },
            unique_id="pbl-abc123",
        )
        entry.add_to_hass(hass)
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    mock_sock_cls.assert_called_once_with("192.168.1.50", 8081, loop=hass.loop)


async def test_setup_entry_socket_offline_loads_with_unavailable_entities(
    hass: HomeAssistant, mock_pitboss: Mock
) -> None:
    """A powered-off socket grill still loads with unavailable entities."""
    with patch("pytboss.socket.SocketConnection", autospec=True):
        mock_pitboss.is_connected.return_value = False
        mock_pitboss.start.side_effect = GrillUnavailable("refused")

        entry = MockConfigEntry(
            title="title",
            domain=DOMAIN,
            data={
                CONF_DEVICE_ID: "PBL-ABC123",
                CONF_MODEL: "PBV4PS2",
                CONF_PASSWORD: "",
                CONF_PROTOCOL: PROTOCOL_SOCKET,
                CONF_HOST: "192.168.1.50",
            },
            unique_id="pbl-abc123",
        )
        entry.add_to_hass(hass)
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    climate = hass.states.get("climate.pbl_abc123_grill_temperature")
    assert climate is not None
    assert climate.state == STATE_UNAVAILABLE


async def test_setup_entry_socket_invalid_host_fails_permanently(
    hass: HomeAssistant,
    model: str,
) -> None:
    entry = MockConfigEntry(
        title="title",
        domain=DOMAIN,
        data={
            CONF_DEVICE_ID: "PBL-ABC123",
            CONF_MODEL: model,
            CONF_PASSWORD: "",
            CONF_PROTOCOL: PROTOCOL_SOCKET,
            CONF_HOST: "192.168.1.50:99999",
        },
        unique_id="pbl-abc123",
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_ERROR
