"""Constants for pitboss."""

import ipaddress
from datetime import timedelta
from logging import Logger, getLogger

from pytboss.socket import DEFAULT_PORT as DEFAULT_SOCKET_PORT

LOGGER: Logger = getLogger(__package__)

NAME = "PitBoss"
DOMAIN = "pitboss"
MANUFACTURER = NAME
# Time between polls. It depends on the state of the grill.
#
# In standby, very little changes, and each poll needs several requests. When
# the grill is on, the temperatures change and the user sees each delay.
# Before, the interval was always 30 s. These two values halve the requests on
# a day when the grill is not used. A four-hour cook also uses slightly fewer
# requests in total.
#
# These values are constants. They are not in the options flow.
ACTIVE_SCAN_INTERVAL = timedelta(seconds=10)
STANDBY_SCAN_INTERVAL = timedelta(seconds=60)
# Number of failed polls in sequence before the poll interval becomes longer.
# One failure is frequently a short problem during a cook. If we slowed down
# after one failure, a lost 10 s poll would become a 60 s gap while the grill
# is in use.
FAILURES_BEFORE_BACKOFF = 2
# Maximum time, in seconds, that a grill can reject the password before the
# integration stops the polls and asks for a new password. This applies only to
# a grill that worked before.
#
# A 401 error does not always mean that the password changed. pytboss uses the
# grill's uptime to make the key that it sends, and keeps that uptime for 60 s.
# After a grill restarts, the stored uptime is wrong and the grill rejects each
# key, although the password is correct. This time must be longer than those 60
# s plus one slow poll. If it is not, a restart looks the same as a new
# password.
AUTH_FAILURE_GRACE = 180.0
# Diagnostic values change slowly. Do not read them on each poll.
SYS_INFO_INTERVAL = 60.0
PROTOCOL_WSS = "wss"
PROTOCOL_BLE = "ble"
PROTOCOL_LOCAL = "local"
PROTOCOL_SOCKET = "socket"
HOST_PROTOCOLS = (PROTOCOL_LOCAL, PROTOCOL_SOCKET)
ALL_PROTOCOLS = (PROTOCOL_BLE, PROTOCOL_LOCAL, PROTOCOL_SOCKET, PROTOCOL_WSS)
DEFAULT_PROTOCOL = PROTOCOL_WSS


def parse_socket_host(
    raw: str, default_port: int = DEFAULT_SOCKET_PORT
) -> tuple[str, int]:
    """Split a socket host string into `(host, port)`.

    Accepts `host`, `host:port`, `[ipv6]`, `[ipv6]:port`, or a bare IPv6
    address without a port. Raises `ValueError` if the host is empty or
    malformed, or if the port is not an ASCII integer in `1..65535`.
    """
    value = raw.strip()
    if not value:
        raise ValueError("Host is required")
    if any(ch.isspace() for ch in value) or "/" in value:
        raise ValueError(f"Invalid host: {raw}")

    if value.startswith("["):
        end = value.find("]")
        if end == -1:
            raise ValueError(f"Invalid IPv6 host: {raw}")
        host = value[1:end]
        rest = value[end + 1 :]
        try:
            ipaddress.IPv6Address(host)
        except ValueError as ex:
            raise ValueError(f"Invalid IPv6 host: {raw}") from ex
        if not rest:
            return host, default_port
        if not rest.startswith(":"):
            raise ValueError(f"Invalid host/port: {raw}")
        port_str = rest[1:]
    elif value.count(":") == 1:
        host, port_str = value.rsplit(":", 1)
        if not host:
            raise ValueError("Host is required")
        _validate_hostname(host, raw)
    elif ":" in value:
        try:
            ipaddress.IPv6Address(value)
        except ValueError as ex:
            raise ValueError(f"Invalid host: {raw}") from ex
        return value, default_port
    else:
        _validate_hostname(value, raw)
        return value, default_port

    if not (port_str.isascii() and port_str.isdigit()):
        raise ValueError(f"Invalid port: {port_str}")
    port = int(port_str)
    if not 1 <= port <= 65535:
        raise ValueError(f"Port out of range: {port}")
    return host, port


def _validate_hostname(host: str, raw: str) -> None:
    """Ensure a non-IPv6 host can be encoded as IDNA without crashing DNS lookup."""
    try:
        host.encode("idna")
    except UnicodeError as ex:
        raise ValueError(f"Invalid host: {raw}") from ex


DEFAULT_PROBE_MIN_TEMP = 50
DEFAULT_PROBE_MAX_TEMP = 250
DEFAULT_PROBE_FAHRENHEIT_STEP = 1
DEFAULT_PROBE_CELSIUS_STEP = 1
# The change in setpoint for each press of the control. In some ranges the
# board accepts smaller steps than this.
# `PitBossDataUpdateCoordinator.snap_setpoint` always rounds the value to one
# that the board accepts. These constants only keep the steps of the slider
# near the real ones.
GRILL_FAHRENHEIT_STEP = 5
GRILL_CELSIUS_STEP = 1


def probe_label(has_mpc: bool, probe_number: int) -> str:
    """Return the label that the vendor's app shows for a probe port.

    This logic comes from `getProbeLabel` in the Pit Boss Android app (2.10.3).
    On a grill with a control port, probe 1 is that port. The other probes keep
    their protocol number.

    The app's `isMpcProbe(n, settings)` is `settings.hasMpc === true && n ===
    1`, so only probe 1 is the control probe. Its label is
    `mpcType.toUpperCase()`, and the default is `MPC`. The label of each other
    probe is `"P" + n`, so the numbers do not change.

    Grills without a control port use the labels "Probe 1", "Probe 2" and so
    on.
    """
    if not has_mpc:
        return f"Probe {probe_number}"
    return "MPC" if probe_number == 1 else f"P{probe_number}"


MCU_SETTLE_SECONDS = 6
"""Seconds to show a requested value before we use the grill's value again.

The board clears its stored status when it sends a command to the grill's main
controller (MCU). The next poll can still contain the old value. If an entity
showed that value, it would appear to go back to the previous setting.
"""

# Remote start is off until the user enables it in the integration options.
CONF_ENABLE_REMOTE_START = "enable_remote_start"
