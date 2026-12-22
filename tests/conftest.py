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
    """Return a live entity object, without the Home Assistant state machine.

    Use this to test code that runs only when the entity has no data. Home
    Assistant does not write the state of an unavailable entity, so that code
    does not run there.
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
    """Enable an entity that is disabled by default, and return its entity ID.

    This function reloads the entry, because Home Assistant creates the entity
    only when the platform is set up again.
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
    """Replace the BlueZ advertisement history, so that the tests run without Linux.

    pytest-homeassistant always selects the Linux backend of
    bluetooth_adapters. It patches refresh() and the adapters of that backend,
    but not the history property. The bluetooth component reads that property
    during setup, through dbus_fast, which exists only on Linux. On other
    systems, the import sets unpack_variants to None and the read raises a
    TypeError. Each test that sets up the integration then fails, but CI passes
    because it runs on Linux.
    """
    with patch("bluetooth_adapters.systems.linux.LinuxAdapters.history", {}):
        yield


@pytest.fixture(autouse=True)
def mock_bluetooth(enable_bluetooth) -> Generator[None]:
    """Mock Bluetooth for all tests.

    On macOS, the mocked adapter from `enable_bluetooth` cannot start its Bleak
    scanner, because `dbus_fast` exists only on Linux. `async_scanner_count` is
    then 0, although the bluetooth component is loaded. This fixture sets the
    count to 1, so that the tests give the same results on macOS and Linux. The
    tests for a missing adapter set a different value.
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
    """Return a mock config entry."""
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
        # Check the state of the entry, not `async_domains()`. That function
        # returns the domains of all registered entries, in all states. It is
        # true after `add_to_hass`, even when the setup raised
        # `ConfigEntryNotReady`. All tests use this fixture, so this check
        # makes sure that the setup was successful.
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
    """Return the patched PitBoss class, to check the constructor arguments."""
    with patch("pytboss.api.PitBoss", autospec=True) as mock_cls:
        api = mock_cls.return_value
        api.spec = spec
        # PitBoss.__init__ sets `config` and `fs`, so autospec does not include
        # them.
        api.config = Mock()
        api.config.get_info = AsyncMock(return_value={})
        # autospec returns a Mock or an AsyncMock for these. The real functions
        # return a dictionary.
        api.get_probe_targets = AsyncMock(return_value={})
        api.get_firmware_version = AsyncMock(return_value={})
        yield mock_cls


@pytest.fixture
def mock_pitboss(mock_pitboss_cls: Mock) -> Mock:
    return mock_pitboss_cls.return_value
