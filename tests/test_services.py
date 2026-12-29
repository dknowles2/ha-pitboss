import json
import pathlib
from collections.abc import Awaitable, Callable
from dataclasses import replace
from unittest.mock import Mock

import probatio
import pytest
from homeassistant.const import CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.util.yaml import load_yaml
from pytboss.api import NotificationFlag
from pytboss.exceptions import RPCError, Unauthorized, UnsupportedOperation
from pytboss.grills import Command
from pytest_homeassistant.common import MockConfigEntry

from custom_components.pitboss.const import CONF_ENABLE_REMOTE_START, DOMAIN

pytestmark = pytest.mark.parametrize("model", ["PBV4PS2"])


def _device_id(hass: HomeAssistant) -> str:
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, "mygrill"), entry.entry_id
    )
    assert device is not None
    return device.id


async def test_sets_the_password_and_keeps_the_entry_in_sync(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    """The new password goes to the config entry, so it is used after a restart."""
    entry = await mock_add_config_entry()
    mock_pitboss.is_connected.return_value = True

    await hass.services.async_call(
        DOMAIN,
        "set_grill_password",
        {"device_id": _device_id(hass), CONF_PASSWORD: "hunter2"},
        blocking=True,
    )

    mock_pitboss.set_grill_password.assert_awaited_once_with("hunter2")
    assert entry.data[CONF_PASSWORD] == "hunter2"


async def test_removing_the_password_stores_an_empty_one(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    entry = await mock_add_config_entry()
    mock_pitboss.is_connected.return_value = True

    await hass.services.async_call(
        DOMAIN, "set_grill_password", {"device_id": _device_id(hass)}, blocking=True
    )

    mock_pitboss.set_grill_password.assert_awaited_once_with("")
    assert entry.data[CONF_PASSWORD] == ""


async def test_refuses_while_disconnected(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    """The action fails when the grill is off, and changes nothing."""
    await mock_add_config_entry()
    mock_pitboss.is_connected.return_value = False

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN,
            "set_grill_password",
            {"device_id": _device_id(hass), CONF_PASSWORD: "hunter2"},
            blocking=True,
        )
    mock_pitboss.set_grill_password.assert_not_awaited()


async def test_rejects_an_unknown_device(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    await mock_add_config_entry()
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN,
            "set_grill_password",
            {"device_id": "nope", CONF_PASSWORD: "hunter2"},
            blocking=True,
        )


async def test_a_failed_change_leaves_the_entry_alone(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    """If the grill does not change the password, the config entry stays the same."""
    entry = await mock_add_config_entry()
    mock_pitboss.is_connected.return_value = True
    mock_pitboss.set_grill_password.side_effect = RuntimeError("boom")

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN,
            "set_grill_password",
            {"device_id": _device_id(hass), CONF_PASSWORD: "hunter2"},
            blocking=True,
        )
    assert entry.data[CONF_PASSWORD] == "asdfasdf"


async def test_a_rejected_password_offers_reauth(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    """A rejected password change starts a reauth flow.

    The grill needs its current password before it changes the password. A
    rejection means that Home Assistant has the wrong one. Without the flow,
    the user sees an error but cannot correct it.
    """
    entry = await mock_add_config_entry()
    mock_pitboss.is_connected.return_value = True
    mock_pitboss.set_grill_password.side_effect = Unauthorized("Unauthorized", 401)

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN,
            "set_grill_password",
            {"device_id": _device_id(hass), CONF_PASSWORD: "hunter2"},
            blocking=True,
        )
    await hass.async_block_till_done()

    assert entry.data[CONF_PASSWORD] == "asdfasdf"
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [f for f in flows if f["context"].get("source") == "reauth"]


async def test_start_grill_offers_reauth_on_a_rejected_password(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    """A rejected start command starts a reauth flow.

    The grill checks the password for this command also. The user must see a
    clear error and the reauth flow, as for set_grill_password, and not an
    unknown error.
    """
    entry = await mock_add_config_entry()
    hass.config_entries.async_update_entry(
        entry, options={CONF_ENABLE_REMOTE_START: True}
    )
    mock_pitboss.is_connected.return_value = True
    mock_pitboss.turn_grill_on.side_effect = Unauthorized("Unauthorized", 401)

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN,
            "start_grill",
            {"device_id": _device_id(hass)},
            blocking=True,
        )
    await hass.async_block_till_done()

    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [f for f in flows if f["context"].get("source") == "reauth"]


async def test_start_grill_wraps_other_failures(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    """A failed start gives a clear service error, not an unknown error."""
    entry = await mock_add_config_entry()
    hass.config_entries.async_update_entry(
        entry, options={CONF_ENABLE_REMOTE_START: True}
    )
    mock_pitboss.is_connected.return_value = True
    mock_pitboss.turn_grill_on.side_effect = TimeoutError("no answer")

    with pytest.raises(HomeAssistantError, match="Could not start the grill"):
        await hass.services.async_call(
            DOMAIN,
            "start_grill",
            {"device_id": _device_id(hass)},
            blocking=True,
        )


async def test_a_real_grill_that_is_not_loaded_is_named_as_such(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
) -> None:
    """The error says that the grill is not loaded, when setup will try again.

    The old message, "not a PitBoss grill", made users look for an error in
    their automation and not at the grill.
    """
    entry = await mock_add_config_entry()
    device_id = _device_id(hass)
    # Simulate a grill that is not loaded. A failed setup removes the
    # coordinator, but the device stays in the registry.
    hass.data[DOMAIN].pop(entry.entry_id)

    with pytest.raises(HomeAssistantError, match="not loaded"):
        await hass.services.async_call(
            DOMAIN,
            "set_grill_password",
            {"device_id": device_id, CONF_PASSWORD: "x"},
            blocking=True,
        )


async def test_start_grill_refuses_unless_enabled(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    """Remote start is off by default. The user must enable it."""
    entry = await mock_add_config_entry()
    coordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data({"moduleIsOn": False})
    await hass.async_block_till_done()

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN, "start_grill", {"device_id": _device_id(hass)}, blocking=True
        )

    mock_pitboss.turn_grill_on.assert_not_awaited()


async def test_start_grill_lights_the_grill(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    entry = await mock_add_config_entry()
    hass.config_entries.async_update_entry(
        entry, options={CONF_ENABLE_REMOTE_START: True}
    )
    await hass.async_block_till_done()
    coordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data({"moduleIsOn": False})
    await hass.async_block_till_done()

    await hass.services.async_call(
        DOMAIN, "start_grill", {"device_id": _device_id(hass)}, blocking=True
    )

    mock_pitboss.turn_grill_on.assert_awaited_once_with()


@pytest.mark.parametrize(
    "error", ["noPellets", "highTempErr", "erL", "fanErr", "motorErr", "hotErr"]
)
async def test_start_grill_refuses_on_an_error(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
    error: str,
) -> None:
    """Each error flag that makes a start unsafe prevents the start."""
    entry = await mock_add_config_entry()
    hass.config_entries.async_update_entry(
        entry, options={CONF_ENABLE_REMOTE_START: True}
    )
    await hass.async_block_till_done()
    coordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data({"moduleIsOn": False, error: True})
    await hass.async_block_till_done()

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN, "start_grill", {"device_id": _device_id(hass)}, blocking=True
        )

    mock_pitboss.turn_grill_on.assert_not_awaited()


async def test_start_grill_refuses_when_already_on(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    entry = await mock_add_config_entry()
    hass.config_entries.async_update_entry(
        entry, options={CONF_ENABLE_REMOTE_START: True}
    )
    await hass.async_block_till_done()
    coordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_set_updated_data({"moduleIsOn": True})
    await hass.async_block_till_done()

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN, "start_grill", {"device_id": _device_id(hass)}, blocking=True
        )

    mock_pitboss.turn_grill_on.assert_not_awaited()


def _enable_clear_notification(mock_pitboss: Mock) -> None:
    orig_spec = mock_pitboss.spec
    commands = {
        **orig_spec.control_board.commands,
        "clear-notification": Command(
            slug="clear-notification", _hex="FE00", _js_func=None
        ),
    }
    mock_pitboss.spec = replace(
        orig_spec,
        control_board=replace(orig_spec.control_board, commands=commands),
    )


async def test_clear_notification_single_combined_and_duplicate_bitmask(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    _enable_clear_notification(mock_pitboss)
    await mock_add_config_entry()
    mock_pitboss.is_connected.return_value = True

    await hass.services.async_call(
        DOMAIN,
        "clear_notification",
        {
            "device_id": _device_id(hass),
            "notification": "high_temperature_alert",
        },
        blocking=True,
    )
    mock_pitboss.clear_notification.assert_awaited_once_with(
        NotificationFlag.HIGH_TEMPERATURE_ALERT, reset=False
    )

    mock_pitboss.clear_notification.reset_mock()
    await hass.services.async_call(
        DOMAIN,
        "clear_notification",
        {
            "device_id": _device_id(hass),
            "notification": [
                "probe_1_temperature_reached",
                "ready_alert",
                "ready_alert",
            ],
            "reset": True,
        },
        blocking=True,
    )
    mock_pitboss.clear_notification.assert_awaited_once_with(
        NotificationFlag.PROBE_1_TEMPERATURE_REACHED | NotificationFlag.READY_ALERT,
        reset=True,
    )


async def test_clear_notification_rejects_unsupported_board_even_when_offline(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    await mock_add_config_entry()
    mock_pitboss.is_connected.return_value = False

    with pytest.raises(ServiceValidationError, match="does not support"):
        await hass.services.async_call(
            DOMAIN,
            "clear_notification",
            {
                "device_id": _device_id(hass),
                "notification": ["ready_alert"],
            },
            blocking=True,
        )
    mock_pitboss.clear_notification.assert_not_awaited()


async def test_clear_notification_refuses_while_disconnected(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    _enable_clear_notification(mock_pitboss)
    await mock_add_config_entry()
    mock_pitboss.is_connected.return_value = False

    with pytest.raises(HomeAssistantError, match="not connected"):
        await hass.services.async_call(
            DOMAIN,
            "clear_notification",
            {
                "device_id": _device_id(hass),
                "notification": ["ready_alert"],
            },
            blocking=True,
        )
    mock_pitboss.clear_notification.assert_not_awaited()


async def test_clear_notification_unsupported_operation_fallback(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    _enable_clear_notification(mock_pitboss)
    await mock_add_config_entry()
    mock_pitboss.is_connected.return_value = True
    mock_pitboss.clear_notification.side_effect = UnsupportedOperation

    with pytest.raises(HomeAssistantError, match="does not support"):
        await hass.services.async_call(
            DOMAIN,
            "clear_notification",
            {
                "device_id": _device_id(hass),
                "notification": ["ready_alert"],
            },
            blocking=True,
        )


@pytest.mark.parametrize(
    "raised",
    [RPCError("boom", 500), TimeoutError(), RuntimeError("unexpected")],
)
async def test_clear_notification_wraps_other_failures(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
    raised: Exception,
) -> None:
    _enable_clear_notification(mock_pitboss)
    await mock_add_config_entry()
    mock_pitboss.is_connected.return_value = True
    mock_pitboss.clear_notification.side_effect = raised

    with pytest.raises(
        HomeAssistantError, match="Could not clear notification"
    ) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            "clear_notification",
            {
                "device_id": _device_id(hass),
                "notification": ["ready_alert"],
            },
            blocking=True,
        )
    assert exc_info.value.__cause__ is raised


async def test_clear_notification_unauthorized_starts_reauth(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    mock_pitboss: Mock,
) -> None:
    _enable_clear_notification(mock_pitboss)
    await mock_add_config_entry()
    mock_pitboss.is_connected.return_value = True
    mock_pitboss.clear_notification.side_effect = Unauthorized("nope", 401)

    with pytest.raises(HomeAssistantError, match="rejected the password"):
        await hass.services.async_call(
            DOMAIN,
            "clear_notification",
            {
                "device_id": _device_id(hass),
                "notification": ["ready_alert"],
            },
            blocking=True,
        )
    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert any(flow["context"].get("source") == "reauth" for flow in flows)


@pytest.mark.parametrize(
    "payload",
    [
        {"notification": []},
        {"notification": ["not_a_real_flag"]},
        {"notification": 1},
        {"notification": [1]},
        {"notification": [None]},
        {"notification": None},
        {"notification": True},
        {"notification": {}},
        {"notification": ["ready_alert"], "reset": "maybe"},
        {"notification": ["ready_alert"], "reset": None},
    ],
)
async def test_clear_notification_rejects_invalid_inputs(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockConfigEntry]],
    payload: dict,
) -> None:
    await mock_add_config_entry()
    with pytest.raises(probatio.Invalid):
        await hass.services.async_call(
            DOMAIN,
            "clear_notification",
            {"device_id": _device_id(hass), **payload},
            blocking=True,
        )


@pytest.mark.parametrize("lang", ["en", "pt"])
def test_clear_notification_services_yaml_and_translations_cover_all_flags(
    lang: str, model: str
) -> None:
    del model
    component_dir = (
        pathlib.Path(__file__).parent.parent / "custom_components" / "pitboss"
    )
    services_yaml = load_yaml(str(component_dir / "services.yaml"))
    assert isinstance(services_yaml, dict)
    yaml_options = services_yaml["clear_notification"]["fields"]["notification"][
        "selector"
    ]["select"]["options"]
    assert len(yaml_options) == len(set(yaml_options))

    translations = json.loads(
        (component_dir / "translations" / f"{lang}.json").read_text()
    )
    translated_options = translations["selector"]["notification"]["options"]
    expected_flags = {flag.name.lower() for flag in NotificationFlag if flag.name}
    assert set(yaml_options) == expected_flags
    assert set(translated_options) == expected_flags
