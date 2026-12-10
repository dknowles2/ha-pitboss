from collections.abc import Awaitable, Callable, Generator
from unittest.mock import AsyncMock, Mock, patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_DEVICE_ID, CONF_MODEL, CONF_PASSWORD, CONF_PROTOCOL
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_platform as ep
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import Entity
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM, UnitSystem
from pytboss.grills import Grill, get_grill
from pytest_homeassistant.common import MockConfigEntry

from custom_components.pitboss.const import DOMAIN, PROTOCOL_WSS


def get_entity[EntityT: Entity](
    hass: HomeAssistant,
    platform_domain: str,
    entity_id: str,
    entity_type: type[EntityT],
) -> EntityT:
    """Look up a live entity object bypassing the HA state machine.

    Useful for exercising code paths (like a falsy-data fallback) that HA's
    own state-write pipeline skips once an entity is marked unavailable.
    """
    for platform in ep.async_get_platforms(hass, DOMAIN):
        if platform.domain == platform_domain:
            entity = platform.entities[entity_id]
            assert isinstance(entity, entity_type)
            return entity
    raise AssertionError(f"{platform_domain} platform not found")


async def enable_entity(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    platform_domain: str,
    unique_id: str,
) -> str:
    """Turn on an entity that ships disabled, and return its entity id.

    Reloads the entry, because a registry row going from disabled to enabled
    is only acted on when the platform next sets up.
    """
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id(platform_domain, DOMAIN, unique_id)
    assert entity_id is not None
    registry.async_update_entity(entity_id, disabled_by=None)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    return entity_id


@pytest.fixture(autouse=True, scope="session")
def mock_bluetooth_adapter_history() -> Generator[None]:
    """Stub out the BlueZ advertisement history so the suite runs off Linux.

    pytest-homeassistant forces bluetooth_adapters onto its Linux backend for
    determinism, and patches that backend's refresh() and adapters -- but not
    its history property. Setting up the bluetooth component reads that
    property, which goes through dbus_fast, a Linux-only dependency. Where it
    is absent the import falls back to unpack_variants = None and the read
    raises TypeError, so every test that sets up the integration fails while
    CI, which runs on Linux, stays green.
    """
    with patch("bluetooth_adapters.systems.linux.LinuxAdapters.history", {}):
        yield


@pytest.fixture(autouse=True)
def mock_bluetooth(enable_bluetooth) -> Generator[None]:
    """Auto mock bluetooth.

    On macOS, `enable_bluetooth`'s mocked adapter fails to start its Bleak
    scanner because `dbus_fast` is Linux-only, leaving `async_scanner_count`
    at 0 even though the bluetooth component itself is loaded. Stubbing it to
    1 keeps macOS and Linux test runs consistent; tests for the no-adapter
    case override it explicitly.
    """
    with patch(
        "homeassistant.components.bluetooth.async_scanner_count",
        return_value=1,
    ):
        yield


@pytest.fixture
def model() -> str:
    return "DEFAULT-MODEL"


@pytest.fixture
def spec(model: str) -> Grill:
    return get_grill(model)


@pytest.fixture
def mock_config_entry(model: str) -> MockConfigEntry:
    """Mock ConfigEntry."""
    return MockConfigEntry(
        title="title",
        domain=DOMAIN,
        data={
            CONF_DEVICE_ID: "mygrill",
            CONF_MODEL: model,
            CONF_PASSWORD: "asdfasdf",
            CONF_PROTOCOL: PROTOCOL_WSS,
        },
        unique_id="mygrillid",
    )


@pytest.fixture
def units() -> UnitSystem:
    return US_CUSTOMARY_SYSTEM


@pytest.fixture
async def mock_add_config_entry(
    hass: HomeAssistant,
    units: UnitSystem,
    mock_config_entry: MockConfigEntry,
    mock_wss_conn: Mock,
    mock_pitboss: Mock,
) -> Callable[[], Awaitable[MockConfigEntry]]:
    async def callback() -> MockConfigEntry:
        hass.config.units = units
        mock_pitboss.get_state.return_value = {}
        mock_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
        # The entry's own state, not `async_domains()`. That returns the
        # domains of *registered* entries whatever state they are in, so
        # it is true from `add_to_hass` onward -- including for a setup
        # that raised `ConfigEntryNotReady` and left the entry retrying.
        # Every test in the suite comes through here, so the guard being
        # vacuous meant none of them checked that setup worked.
        assert mock_config_entry.state is ConfigEntryState.LOADED
        return mock_config_entry

    return callback


@pytest.fixture
def mock_conn() -> Generator[Mock]:
    with patch("pytboss.transport.Transport", autospec=True) as mock_conn_cls:
        yield mock_conn_cls.return_value


@pytest.fixture
def mock_wss_conn() -> Generator[Mock]:
    with patch("pytboss.wss.WebSocketConnection", autospec=True) as mock_conn_cls:
        yield mock_conn_cls.return_value


@pytest.fixture
def mock_pitboss_cls(spec: Grill) -> Generator[Mock]:
    """The patched PitBoss class, for asserting on constructor arguments."""
    with patch("pytboss.api.PitBoss", autospec=True) as mock_cls:
        api = mock_cls.return_value
        api.spec = spec
        # `config` and `fs` are set in PitBoss.__init__, so autospec does not
        # know about them.
        api.config = Mock()
        api.config.get_info = AsyncMock(return_value={})
        # autospec gives these Mock/AsyncMock return values; both return dicts.
        api.get_probe_targets = AsyncMock(return_value={})
        api.get_firmware_version = AsyncMock(return_value={})
        yield mock_cls


@pytest.fixture
def mock_pitboss(mock_pitboss_cls: Mock) -> Mock:
    return mock_pitboss_cls.return_value
