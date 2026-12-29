import json
import pathlib
import threading
from unittest.mock import Mock, patch

import pytest
from bleak.backends.device import BLEDevice
from homeassistant import config_entries
from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.const import (
    CONF_DEVICE_ID,
    CONF_HOST,
    CONF_MODEL,
    CONF_PASSWORD,
    CONF_PROTOCOL,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytboss import grills
from pytboss.exceptions import (
    GrillUnavailable,
    NotConnectedError,
    RPCError,
    Unauthorized,
)
from pytest_homeassistant.common import MockConfigEntry

from custom_components.pitboss.const import (
    DOMAIN,
    PROTOCOL_LOCAL,
    PROTOCOL_SOCKET,
    PROTOCOL_WSS,
    parse_socket_host,
)


def _bluetooth_service_info(name: str) -> BluetoothServiceInfoBleak:
    return BluetoothServiceInfoBleak(
        name=name,
        address="AA:BB:CC:DD:EE:FF",
        rssi=-60,
        manufacturer_data={},
        service_data={},
        service_uuids=[],
        source="local",
        device=BLEDevice(address="AA:BB:CC:DD:EE:FF", name=name, details=None),
        advertisement=None,
        connectable=True,
        time=0.0,
        tx_power=None,
    )


async def test_user_flow_shows_form(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"


async def test_user_flow_unknown_grill_aborts(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DEVICE_ID: "ZZZZZZZZ-ABC123"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unknown_grill"


async def test_user_flow_shows_more_info_form(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DEVICE_ID: "PBL-ABC123"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "more_info"


async def test_user_input_is_normalized(hass: HomeAssistant) -> None:
    """The flow accepts a device ID in lowercase or with spaces around it.

    Real IDs are uppercase, and the board search is case-sensitive. Before the
    correction, " pbl-abc123 " stopped the flow with unknown_grill.
    """
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DEVICE_ID: "  pbl-abc123  "}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "more_info"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_MODEL: "PBV4PS2",
            CONF_PASSWORD: "",
            CONF_PROTOCOL: PROTOCOL_WSS,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_DEVICE_ID] == "PBL-ABC123"


async def test_user_flow_creates_entry(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DEVICE_ID: "PBL-ABC123"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_MODEL: "PBV4PS2",
            CONF_PASSWORD: "hunter2",
            CONF_PROTOCOL: PROTOCOL_WSS,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "PBL-ABC123"
    assert result["data"] == {
        CONF_DEVICE_ID: "PBL-ABC123",
        CONF_MODEL: "PBV4PS2",
        CONF_PASSWORD: "hunter2",
        CONF_PROTOCOL: PROTOCOL_WSS,
        # All entries have this field. It is empty for the other protocols.
        CONF_HOST: "",
    }


@pytest.mark.parametrize("control_board", ["PBL2", "LBL", "LFS"])
async def test_user_flow_offers_that_control_boards_models(
    hass: HomeAssistant, control_board: str
) -> None:
    """The flow lists the models for the board that the grill advertises.

    Before, pytboss had no definitions for PBL2, LBL and LFS. The flow changed
    PBL2 to PBL3, and stopped for LBL and LFS. The user could discover such a
    grill but could not add it.
    """
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DEVICE_ID: f"{control_board}-ABC123"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "more_info"
    data_schema = result["data_schema"]
    assert data_schema is not None
    models = set(data_schema.schema[CONF_MODEL].container)
    assert models == {g.name for g in grills.get_grills(control_board)}
    assert models


async def test_user_flow_pbl2_is_not_rewritten_to_pbl3(hass: HomeAssistant) -> None:
    """A PBL2 grill uses the PBL2 definitions, not the PBL3 ones.

    The two boards use different formats for temperatures, so the wrong board
    gives wrong temperatures.
    """
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DEVICE_ID: "PBL2-ABC123"}
    )
    data_schema = result["data_schema"]
    assert data_schema is not None
    models = set(data_schema.schema[CONF_MODEL].container)
    assert models != {g.name for g in grills.get_grills("PBL3")}


async def test_user_flow_already_configured_aborts(hass: HomeAssistant) -> None:
    existing_entry = MockConfigEntry(
        title="title",
        domain=DOMAIN,
        data={
            CONF_DEVICE_ID: "PBL-ABC123",
            CONF_MODEL: "PBV4PS2",
            CONF_PASSWORD: "asdfasdf",
            CONF_PROTOCOL: PROTOCOL_WSS,
        },
        unique_id="pbl-abc123",
    )
    existing_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DEVICE_ID: "PBL-ABC123"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_bluetooth_flow_shows_confirm(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_BLUETOOTH},
        data=_bluetooth_service_info("PBL-ABC123"),
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "bluetooth_confirm"
    assert result["description_placeholders"] == {"name": "PBL-ABC123"}


async def test_bluetooth_flow_confirm_advances_to_more_info(
    hass: HomeAssistant,
) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_BLUETOOTH},
        data=_bluetooth_service_info("PBL-ABC123"),
    )
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "more_info"


def _reconfigure_entry() -> MockConfigEntry:
    return MockConfigEntry(
        title="title",
        domain=DOMAIN,
        data={
            CONF_DEVICE_ID: "PBL-ABC123",
            CONF_MODEL: "PBV4PS2",
            CONF_PASSWORD: "oldpw",
            CONF_PROTOCOL: PROTOCOL_WSS,
        },
        unique_id="pbl-abc123",
    )


async def test_reconfigure_flow_shows_prefilled_form(hass: HomeAssistant) -> None:
    entry = _reconfigure_entry()
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_reconfigure_flow_updates_entry(
    hass: HomeAssistant,
    mock_wss_conn: Mock,
    mock_pitboss: Mock,
) -> None:
    # A reconfigure reloads the entry. Mock the WSS connection and the API, so
    # that the reload needs no real network connection. The protocol stays WSS.
    mock_pitboss.get_state.return_value = {}
    entry = _reconfigure_entry()
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_MODEL: "PBV4PS2",
            CONF_PASSWORD: "newpw",
            CONF_PROTOCOL: PROTOCOL_WSS,
        },
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_PASSWORD] == "newpw"


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_reconfigure_keeps_a_remap_era_entry_editable(
    hass: HomeAssistant,
    mock_wss_conn: Mock,
    mock_pitboss: Mock,
) -> None:
    """The user can reconfigure an entry whose prefix matches no board.

    The setup finds the model for such an entry by name only. Before the
    correction, the reconfigure flow stopped with unknown_grill, and the user
    could not change the password or the protocol.
    """
    mock_pitboss.get_state.return_value = {}
    entry = MockConfigEntry(
        title="title",
        domain=DOMAIN,
        data={
            CONF_DEVICE_ID: "mygrill",
            CONF_MODEL: "PBV4PS2",
            CONF_PASSWORD: "oldpw",
            CONF_PROTOCOL: PROTOCOL_WSS,
        },
        unique_id="mygrill",
    )
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_MODEL: "PBV4PS2",
            CONF_PASSWORD: "newpw",
            CONF_PROTOCOL: PROTOCOL_WSS,
        },
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_PASSWORD] == "newpw"


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_reconfigure_offers_the_stored_model_off_its_board(
    hass: HomeAssistant,
    mock_wss_conn: Mock,
    mock_pitboss: Mock,
) -> None:
    """The form offers the stored model even if this board does not have it.

    Before the correction, the list did not contain the stored model. The user
    could only select a model that uses a different board and data format.
    """
    mock_pitboss.get_state.return_value = {}
    entry = MockConfigEntry(
        title="title",
        domain=DOMAIN,
        data={
            # PBL2 is a real board, but no PBV4PS2 is sold with it.
            CONF_DEVICE_ID: "PBL2-ABC123",
            CONF_MODEL: "PBV4PS2",
            CONF_PASSWORD: "oldpw",
            CONF_PROTOCOL: PROTOCOL_WSS,
        },
        unique_id="pbl2-abc123",
    )
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_MODEL: "PBV4PS2",
            CONF_PASSWORD: "oldpw",
            CONF_PROTOCOL: PROTOCOL_WSS,
        },
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_MODEL] == "PBV4PS2"


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_reauth_updates_the_password_and_reloads(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_pitboss: Mock,
    mock_wss_conn: Mock,
) -> None:
    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PASSWORD: "newpassword"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_config_entry.data[CONF_PASSWORD] == "newpassword"


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_reauth_accepts_an_empty_password(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_pitboss: Mock,
    mock_wss_conn: Mock,
) -> None:
    """The user can remove the password. The firmware reads an empty one as none."""
    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert mock_config_entry.data[CONF_PASSWORD] == ""


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_reauth_checks_the_new_password_against_the_grill(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_pitboss_cls: Mock,
    mock_wss_conn: Mock,
) -> None:
    """The check uses the new password, and the same call as the coordinator."""
    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_reauth_flow(hass)
    await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PASSWORD: "newpassword"}
    )
    await hass.async_block_till_done()

    first = mock_pitboss_cls.call_args_list[0]
    assert first.kwargs["password"] == "newpassword"
    assert first.kwargs["control_board"] == "mygrill"


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_reauth_refuses_a_password_the_grill_rejects(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_pitboss: Mock,
    mock_wss_conn: Mock,
) -> None:
    """The flow shows an error for a wrong password.

    Before the correction, the flow saved the password and reported success.
    The reload then failed, and the same repair came back with no explanation
    (#463).
    """
    mock_config_entry.add_to_hass(hass)
    mock_pitboss.get_state.side_effect = Unauthorized("Unauthorized", 401)

    result = await mock_config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PASSWORD: "wrongpassword"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_PASSWORD: "wrong_password"}
    assert mock_config_entry.data[CONF_PASSWORD] == "asdfasdf"
    # The flow closes the temporary connection.
    mock_pitboss.stop.assert_awaited_once()

    mock_pitboss.get_state.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PASSWORD: "rightpassword"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_config_entry.data[CONF_PASSWORD] == "rightpassword"


@pytest.mark.parametrize("model", ["PBV4PS2"])
@pytest.mark.parametrize(
    "raised",
    [
        TimeoutError(),
        NotConnectedError("nothing there"),
        RPCError("something else", -1),
    ],
)
async def test_reauth_saves_a_password_it_cannot_check(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_pitboss: Mock,
    mock_wss_conn: Mock,
    raised: Exception,
) -> None:
    """The flow saves the password without a check when the grill is off.

    If the flow refused it, the user could not complete the repair until the
    grill is on. The reload checks the password when the grill connects.
    """
    mock_config_entry.add_to_hass(hass)
    mock_pitboss.get_state.side_effect = raised

    result = await mock_config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PASSWORD: "newpassword"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_config_entry.data[CONF_PASSWORD] == "newpassword"


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_reauth_does_not_open_a_second_bluetooth_connection(
    hass: HomeAssistant, mock_pitboss_cls: Mock
) -> None:
    """The loaded entry can hold the only connection that the grill permits."""
    entry = MockConfigEntry(
        title="title",
        domain=DOMAIN,
        data={
            CONF_DEVICE_ID: "PBL-ABC123",
            CONF_MODEL: "PBV4PS2",
            CONF_PASSWORD: "asdfasdf",
            CONF_PROTOCOL: "ble",
        },
        unique_id="pbl-abc123",
    )
    entry.add_to_hass(hass)

    with patch("custom_components.pitboss.async_setup_entry", return_value=True):
        result = await entry.start_reauth_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_PASSWORD: "newpassword"}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert entry.data[CONF_PASSWORD] == "newpassword"
    mock_pitboss_cls.assert_not_called()


async def test_model_list_is_built_off_the_event_loop(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The flow reads the model list in the executor.

    The first call reads approximately 180 kB of JSON from the disk. On a new
    installation, this flow makes the first call, because no entry has loaded
    the file into the cache. `async_setup_entry` does the same.
    """
    loop_thread = threading.current_thread()
    called_on: list[threading.Thread] = []
    real_get_grills = grills.get_grills

    def recording_get_grills(*args, **kwargs):
        called_on.append(threading.current_thread())
        return real_get_grills(*args, **kwargs)

    monkeypatch.setattr(grills, "get_grills", recording_get_grills)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DEVICE_ID: "PBL-1234"}
    )

    assert called_on, "the model list was never built"
    assert loop_thread not in called_on


async def test_local_protocol_requires_a_host(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DEVICE_ID: "PBL-ABC123"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_MODEL: "PBV4PS2", CONF_PROTOCOL: PROTOCOL_LOCAL, CONF_HOST: ""},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_HOST: "host_required"}


async def test_local_protocol_checks_the_grill_answers(hass: HomeAssistant) -> None:
    """The flow connects to the address to check it.

    The local interface is a setting on each grill, and it can be off.
    """
    with patch(
        "custom_components.pitboss.config_flow.http.HttpConnection", autospec=True
    ) as mock_http:
        mock_http.return_value.connect.side_effect = NotConnectedError("nothing there")

        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_DEVICE_ID: "PBL-ABC123"}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_MODEL: "PBV4PS2",
                CONF_PROTOCOL: PROTOCOL_LOCAL,
                CONF_HOST: "192.168.1.50",
            },
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_HOST: "cannot_connect"}


@pytest.mark.parametrize(
    ("raised", "expected"),
    [
        (NotConnectedError("nothing there"), "cannot_connect"),
        # This error is not a NotConnectedError. The transport and aiohttp each
        # have a time limit. If the transport's `asyncio.timeout` ends first,
        # the error is a TimeoutError.
        (TimeoutError(), "cannot_connect"),
        (Unauthorized("Unauthorized", 401), "invalid_auth"),
        (RPCError("Expected a JSON object, got str"), "not_a_grill"),
    ],
)
async def test_local_protocol_distinguishes_why_it_failed(
    hass: HomeAssistant, raised: Exception, expected: str
) -> None:
    """Each of the three possible failures has its own error message.

    The failures are: no answer, a grill that refuses the connection, and a
    device that is not a grill. For example, a router's admin page answers with
    status 200 and HTML. A TimeoutError counts as no answer.
    """
    with patch(
        "custom_components.pitboss.config_flow.http.HttpConnection", autospec=True
    ) as mock_http:
        mock_http.return_value.connect.side_effect = raised

        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_DEVICE_ID: "PBL-ABC123"}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_MODEL: "PBV4PS2",
                CONF_PROTOCOL: PROTOCOL_LOCAL,
                CONF_HOST: "192.168.1.50",
            },
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_HOST: expected}


async def test_local_protocol_creates_the_entry(hass: HomeAssistant) -> None:
    with patch(
        "custom_components.pitboss.config_flow.http.HttpConnection", autospec=True
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_DEVICE_ID: "PBL-ABC123"}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_MODEL: "PBV4PS2",
                CONF_PROTOCOL: PROTOCOL_LOCAL,
                CONF_HOST: "192.168.1.50",
            },
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_PROTOCOL] == PROTOCOL_LOCAL
    assert result["data"][CONF_HOST] == "192.168.1.50"


@pytest.mark.parametrize("model", ["PBV4PS2"])
async def test_reconfigure_with_the_same_host_does_not_need_the_grill(
    hass: HomeAssistant,
    mock_pitboss: Mock,
) -> None:
    """The user can change the password of a local entry when the grill is off.

    The stored address was checked when the user set it. Before the correction,
    the flow checked it again, and failed with cannot_connect while the grill
    was off.
    """
    entry = MockConfigEntry(
        title="title",
        domain=DOMAIN,
        data={
            CONF_DEVICE_ID: "PBL-ABC123",
            CONF_MODEL: "PBV4PS2",
            CONF_PASSWORD: "oldpw",
            CONF_PROTOCOL: PROTOCOL_LOCAL,
            CONF_HOST: "192.168.1.50",
        },
        unique_id="pbl-abc123",
    )
    entry.add_to_hass(hass)

    # One patch is sufficient for the flow and for the reload, because `http`
    # in config_flow is the same module object as pytboss.http.
    with patch("pytboss.http.HttpConnection", autospec=True) as mock_http:
        # The grill is off, so a connection would fail. The flow must not try
        # one.
        mock_http.return_value.connect.side_effect = NotConnectedError("off")
        mock_pitboss.get_state.return_value = {}

        result = await entry.start_reconfigure_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_MODEL: "PBV4PS2",
                CONF_PASSWORD: "newpw",
                CONF_PROTOCOL: PROTOCOL_LOCAL,
                CONF_HOST: "192.168.1.50",
            },
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_PASSWORD] == "newpw"
    mock_http.return_value.connect.assert_not_awaited()


async def test_reconfigure_with_a_new_host_still_validates(
    hass: HomeAssistant,
) -> None:
    """The flow checks a new address."""
    entry = MockConfigEntry(
        title="title",
        domain=DOMAIN,
        data={
            CONF_DEVICE_ID: "PBL-ABC123",
            CONF_MODEL: "PBV4PS2",
            CONF_PASSWORD: "oldpw",
            CONF_PROTOCOL: PROTOCOL_LOCAL,
            CONF_HOST: "192.168.1.50",
        },
        unique_id="pbl-abc123",
    )
    entry.add_to_hass(hass)

    with patch(
        "custom_components.pitboss.config_flow.http.HttpConnection",
        autospec=True,
    ) as mock_http:
        mock_http.return_value.connect.side_effect = NotConnectedError("nothing")

        result = await entry.start_reconfigure_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_MODEL: "PBV4PS2",
                CONF_PASSWORD: "oldpw",
                CONF_PROTOCOL: PROTOCOL_LOCAL,
                CONF_HOST: "192.168.1.99",
            },
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_HOST: "cannot_connect"}


async def test_a_host_is_not_required_for_other_protocols(hass: HomeAssistant) -> None:
    """The form always shows this field, but only the local protocol uses it."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DEVICE_ID: "PBL-ABC123"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_MODEL: "PBV4PS2", CONF_PROTOCOL: PROTOCOL_WSS}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_HOST] == ""


async def test_the_discovery_row_names_the_grill(hass: HomeAssistant) -> None:
    """A discovered grill shows its name before it is set up.

    `async_step_bluetooth` sets a `name` placeholder, and `flow_title` in the
    translations uses it. If one of them is missing, the frontend shows the
    title of the integration. Two new grills would then have the same title,
    "PitBoss". The test checks the two together because each needs the other.
    """
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_BLUETOOTH},
        data=_bluetooth_service_info("PBL-ABC123"),
    )
    flow = next(
        f
        for f in hass.config_entries.flow.async_progress()
        if f["flow_id"] == result["flow_id"]
    )
    placeholders = flow["context"]["title_placeholders"]
    assert placeholders == {"name": "PBL-ABC123"}

    translations = json.loads(
        (
            pathlib.Path(__file__).parent.parent
            / "custom_components"
            / "pitboss"
            / "translations"
            / "en.json"
        ).read_text()
    )
    flow_title = translations["config"]["flow_title"]
    assert flow_title.format(**placeholders) == "PBL-ABC123"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("192.168.1.50", ("192.168.1.50", 8081)),
        (" 192.168.1.50:9000 ", ("192.168.1.50", 9000)),
        ("grill.local", ("grill.local", 8081)),
        ("[::1]", ("::1", 8081)),
        ("[::1]:8082", ("::1", 8082)),
        ("fe80::1", ("fe80::1", 8081)),
    ],
)
def test_parse_socket_host_valid(raw: str, expected: tuple[str, int]) -> None:
    assert parse_socket_host(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        ":8081",
        "192.168.1.50:0",
        "192.168.1.50:70000",
        "192.168.1.50:\u0668\u0660\u0668\u0661",
        "192.168.1.50:\u00b2",
        "host:abc",
        "http://192.168.1.50:8081",
        "192.168.1.50:8081:8082",
        "[::1",
        "[]:8081",
        "[not-ipv6]",
        "[192.168.1.50]:8081",
        "[::1]:",
        "[::1]extra",
        "192.168.1.50 :8081",
        "[ ::1 ]:8081",
        "host with spaces",
        "..",
        "a" * 64,
    ],
)
def test_parse_socket_host_invalid(raw: str) -> None:
    with pytest.raises(ValueError):
        parse_socket_host(raw)


async def test_socket_protocol_requires_a_host(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DEVICE_ID: "PBL-ABC123"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_MODEL: "PBV4PS2", CONF_PROTOCOL: PROTOCOL_SOCKET, CONF_HOST: ""},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_HOST: "host_required"}


async def test_socket_protocol_rejects_invalid_host_port(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DEVICE_ID: "PBL-ABC123"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_MODEL: "PBV4PS2",
            CONF_PROTOCOL: PROTOCOL_SOCKET,
            CONF_HOST: "192.168.1.50:99999",
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_HOST: "invalid_host"}


@pytest.mark.parametrize(
    ("method", "raised", "expected"),
    [
        ("connect", GrillUnavailable("refused"), "cannot_connect"),
        ("send_command", NotConnectedError("closed"), "cannot_connect"),
        ("send_command", TimeoutError(), "cannot_connect"),
        ("send_command", Unauthorized("Unauthorized", 401), "invalid_auth"),
        ("send_command", RPCError("No handler for RPC.Ping", 404), "not_a_grill"),
    ],
)
async def test_socket_protocol_distinguishes_why_it_failed(
    hass: HomeAssistant, method: str, raised: Exception, expected: str
) -> None:
    with patch(
        "custom_components.pitboss.config_flow.pb_socket.SocketConnection",
        autospec=True,
    ) as mock_sock:
        getattr(mock_sock.return_value, method).side_effect = raised

        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_DEVICE_ID: "PBL-ABC123"}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_MODEL: "PBV4PS2",
                CONF_PROTOCOL: PROTOCOL_SOCKET,
                CONF_HOST: "192.168.1.50:8082",
            },
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_HOST: expected}
    mock_sock.assert_called_once_with("192.168.1.50", 8082, timeout=10.0)
    mock_sock.return_value.disconnect.assert_awaited_once()


async def test_socket_protocol_creates_entry_when_grill_answers(
    hass: HomeAssistant,
) -> None:
    with (
        patch(
            "custom_components.pitboss.config_flow.pb_socket.SocketConnection",
            autospec=True,
        ) as mock_sock,
        patch(
            "custom_components.pitboss.async_setup_entry",
            return_value=True,
        ),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_DEVICE_ID: "PBL-ABC123"}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_MODEL: "PBV4PS2",
                CONF_PROTOCOL: PROTOCOL_SOCKET,
                CONF_HOST: "192.168.1.50",
            },
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_PROTOCOL] == PROTOCOL_SOCKET
    assert result["data"][CONF_HOST] == "192.168.1.50"
    mock_sock.assert_called_once_with("192.168.1.50", 8081, timeout=10.0)
    mock_sock.return_value.connect.assert_awaited_once()
    mock_sock.return_value.send_command.assert_awaited_once_with(
        "RPC.Ping", {}, timeout=10.0
    )
    mock_sock.return_value.disconnect.assert_awaited_once()


async def test_reconfigure_socket_skips_validation_when_host_is_unchanged(
    hass: HomeAssistant,
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="pbl-abc123",
        data={
            CONF_DEVICE_ID: "PBL-ABC123",
            CONF_MODEL: "PBV4PS2",
            CONF_PASSWORD: "oldpw",
            CONF_PROTOCOL: PROTOCOL_SOCKET,
            CONF_HOST: "192.168.1.50",
        },
    )
    entry.add_to_hass(hass)

    with (
        patch(
            "custom_components.pitboss.config_flow.pb_socket.SocketConnection",
            autospec=True,
        ) as mock_sock,
        patch("custom_components.pitboss.async_setup_entry", return_value=True),
    ):
        result = await entry.start_reconfigure_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_MODEL: "PBV4PS2",
                CONF_PASSWORD: "newpw",
                CONF_PROTOCOL: PROTOCOL_SOCKET,
                CONF_HOST: "192.168.1.50",
            },
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_PASSWORD] == "newpw"
    mock_sock.assert_not_called()


async def test_reconfigure_socket_revalidates_when_port_changes(
    hass: HomeAssistant,
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="pbl-abc123",
        data={
            CONF_DEVICE_ID: "PBL-ABC123",
            CONF_MODEL: "PBV4PS2",
            CONF_PASSWORD: "oldpw",
            CONF_PROTOCOL: PROTOCOL_SOCKET,
            CONF_HOST: "192.168.1.50",
        },
    )
    entry.add_to_hass(hass)

    with patch(
        "custom_components.pitboss.config_flow.pb_socket.SocketConnection",
        autospec=True,
    ) as mock_sock:
        mock_sock.return_value.connect.side_effect = GrillUnavailable("refused")
        result = await entry.start_reconfigure_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_MODEL: "PBV4PS2",
                CONF_PASSWORD: "oldpw",
                CONF_PROTOCOL: PROTOCOL_SOCKET,
                CONF_HOST: "192.168.1.50:8082",
            },
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_HOST: "cannot_connect"}
    mock_sock.assert_called_once_with("192.168.1.50", 8082, timeout=10.0)


async def test_reconfigure_switching_local_to_socket_revalidates_same_host(
    hass: HomeAssistant,
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="pbl-abc123",
        data={
            CONF_DEVICE_ID: "PBL-ABC123",
            CONF_MODEL: "PBV4PS2",
            CONF_PASSWORD: "oldpw",
            CONF_PROTOCOL: PROTOCOL_LOCAL,
            CONF_HOST: "192.168.1.50",
        },
    )
    entry.add_to_hass(hass)

    with patch(
        "custom_components.pitboss.config_flow.pb_socket.SocketConnection",
        autospec=True,
    ) as mock_sock:
        mock_sock.return_value.connect.side_effect = GrillUnavailable("refused")
        result = await entry.start_reconfigure_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_MODEL: "PBV4PS2",
                CONF_PASSWORD: "oldpw",
                CONF_PROTOCOL: PROTOCOL_SOCKET,
                CONF_HOST: "192.168.1.50",
            },
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_HOST: "cannot_connect"}
    mock_sock.assert_called_once_with("192.168.1.50", 8081, timeout=10.0)


async def test_socket_reauth_checks_password_over_socket(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="pbl-abc123",
        data={
            CONF_DEVICE_ID: "PBL-ABC123",
            CONF_MODEL: "PBV4PS2",
            CONF_PASSWORD: "old",
            CONF_PROTOCOL: PROTOCOL_SOCKET,
            CONF_HOST: "192.168.1.50:8082",
        },
    )
    entry.add_to_hass(hass)

    with (
        patch(
            "custom_components.pitboss.config_flow.pb_socket.SocketConnection",
            autospec=True,
        ) as mock_sock,
        patch(
            "custom_components.pitboss.config_flow.api.PitBoss", autospec=True
        ) as mock_api,
    ):
        mock_api.return_value.get_state.side_effect = Unauthorized("nope", 401)
        result = await entry.start_reauth_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_PASSWORD: "wrong"}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_PASSWORD: "wrong_password"}
    mock_sock.assert_called_once_with(
        "192.168.1.50", 8082, timeout=10.0, loop=hass.loop
    )
    mock_api.return_value.stop.assert_awaited_once()
