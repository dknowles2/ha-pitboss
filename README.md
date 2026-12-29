# PitBoss

<!-- ha-marketplace:exclude-start -->
[![GitHub Release][releases-shield]][releases]
[![GitHub Activity][commits-shield]][commits]
[![License][license-shield]](LICENSE)
![Project Maintenance][maintenance-shield]
<!-- ha-marketplace:exclude-end -->

A Home Assistant custom integration to interact with [PitBoss grills and smokers][pitboss].

See [Supported Grills](docs/SUPPORTED_GRILLS.md) for the full list of supported models
and the features (lights, meat probes, primer motor, recipe mode) each one supports in
this integration.

## Features

- **No account and no app needed.** The integration never signs in to a PitBoss account and does not use the PitBoss mobile app.
- **Automatic discovery.** Turn on your grill, and Home Assistant finds it over Bluetooth. You can also add it manually with its device ID.
- **Four connection protocols.** You can use Bluetooth (`ble`), the vendor's relay server (`wss`, the default), a direct HTTP connection (`local`), or a direct local TCP socket (`socket`) if your grill supports it. You choose one during setup, and can change it later with "Reconfigure". They work differently, so see [Connection protocols](#connection-protocols).
- **Easy to change.** You can change the model, password, or protocol without deleting the integration. If the grill starts to reject the password, the integration asks you for the new one.
- **Matches your grill.** The integration creates the light, primer motor, recipe sensors, probes, and probe targets that your grill model has.
- **Updates more often while you cook.** Updates are frequent while the grill is on, and less frequent when it is in standby.
- **Works when the grill is off.** If your grill is off or unplugged when Home Assistant starts, setup still finishes. The entities show as unavailable, and `Connectivity` shows that the grill is disconnected. They become available when the grill comes on.
- **Remote start is off by default, for safety.** At first, the integration cannot light the grill. The power switch and the climate card can only turn it off. If you want remote start, you must enable it in the integration options. This enables the `pitboss.start_grill` action only. The switch and the climate card still cannot light the grill.

### Connection protocols

| | Reaches the grill via | Needs internet |
| --- | --- | --- |
| `ble` | Bluetooth, directly | No |
| `wss` (default) | `socket.dansonscorp.com`, the vendor's relay | **Yes** |
| `local` | HTTP on your own network, directly | No |
| `socket` | TCP socket (port 8081) on your own network, directly | No |

**`wss` is not a local connection.** It is sometimes described as "WiFi", but it connects to Dansons' servers on the internet, and they pass the messages to your grill. It is the default because it is more reliable than Bluetooth. Most connection problems come from Bluetooth range and Bluetooth adapters. If you do not want to use a cloud server, choose `ble`, `local`, or `socket`.

**`local` and `socket` stay on your own network, but not every grill supports them.** `local` connects to a web interface in Mongoose OS firmware (grills with firmware version `16.x` do not have this interface, and other grills have it only if `http.enable` is on). `socket` connects to the local TCP socket on port 8081 (used by newer firmware including `16.x`, with real-time push updates; you can specify `host:port` or `[ipv6]:port` to override the default port). During setup, the integration tries to connect to the address you give. If no grill answers, it tells you and does not add the grill.

**This integration will set up the following platforms:**

| Platform | Description |
| --- | --- |
| `binary_sensor` | Error flags, live fan/igniter/auger state, connectivity, per-probe "target reached", and whether the grill has a meat probe control port |
| `button` | Restart the controller; request fast updates |
| `climate` | Grill temperature and HVAC action; turn off only (safety) |
| `light` | The grill's built-in light, if the model has one |
| `number` | Target temperatures for probes, optional grill setpoint, fan speed, and high/low temperature alerts (where supported) |
| `select` | The temperature unit the grill itself displays, and griddle heat level (where supported) |
| `sensor` | Probe temperatures, recipe progress, firmware version, controller uptime and free memory, and an optional grill temperature |
| `switch` | Grill module power (turn off only) and the primer motor |

### Entity details

- **Climate (`Grill temperature`):** Shows the current temperature, the target temperature, and what the grill is doing. The grill accepts only certain target temperatures and ignores all others, so the integration changes your value to the nearest one that works. If you set the HVAC mode to `off`, the grill turns off and keeps its target temperature.
- **Sensor (`MPC`/`P2`–`P4`, or `Probe 1`–`Probe 4`):** The probe temperatures, in the unit that the grill uses. If the grill has a meat probe control port, probe 1 is named `MPC`, which is the label next to the port. On other grills, the probes have numbers. Only the probes that your grill has are enabled.
- **Number (`… target`):** A target temperature for each probe that the grill supports. You can set a target while the probe is unplugged or the grill is off. The integration keeps the target and sends it when the grill comes on.
- **Number (`Fan speed`):** Sets the target fan speed percentage on grills whose control board supports `set-fan-speed` (no currently catalogued models expose this command yet; it appears automatically as definitions add it). Because the grill does not report back a numeric fan speed, Home Assistant shows and restores the last speed it sent.
- **Number (`High temperature alert` / `Low temperature alert`):** Sets high and low temperature alert thresholds on grills whose control board supports `set-high-temp-alert` / `set-low-temp-alert` (no currently catalogued models expose these commands yet; they appear automatically as definitions add them). Because the grill does not report back alert thresholds, Home Assistant shows and restores the last thresholds it sent.
- **Sensor (`Smoker temperature`), disabled by default:** The temperature of the smoke box. 111 of the 137 models report this value, and other models do not get this entity. It is separate from the grill temperature. It is disabled because we have not compared the value with a real grill. It may not be useful if your grill has no separate smoke box.
- **Sensor (`Chamber temperature`) and number (`Chamber setpoint`), both disabled by default:** The same temperature and the same control as the climate entity, but you can choose their unit. Home Assistant lets you choose the unit of a `sensor` or `number` entity, but not of a `climate` entity. For example, you can show the grill in °F while the rest of Home Assistant uses °C. To do this, enable these two entities and choose the unit in the settings of each one. Keep the climate entity as well, because voice assistants use it and it shows what the grill is doing. If you change one of the two controls, the other changes immediately.
- **Binary sensor (`… target reached`):** One for each probe. It is on when the probe has reached its target.
- **Binary sensor (`Connectivity`):** Shows whether the grill is connected. It stays available when the grill is disconnected, so you can use it in automations.
- **Binary sensor (`Meat probe control`):** Shows whether the grill has a meat probe control port.
- **Binary sensor (errors and state):** Errors for the probes, startup, high temperature, fan, igniter, auger, and empty hopper. There are also sensors that show whether the fan, igniter and auger are on.
- **Select (`Grill temperature unit`):** Changes the unit on the *grill's own panel*. It does not change the unit in Home Assistant, which comes from your Home Assistant unit system.
- **Select (`Griddle heat level`):** Sets the griddle heat level (`low`, `medium`, or `high`) on grills whose control board supports `set-griddle-temp` (no currently catalogued models expose this command yet; it appears automatically as definitions add it). Because the grill does not report back a griddle heat level, Home Assistant shows and restores the last level it sent.
- **Button (`Restart controller`):** Restarts the grill's WiFi controller. Use this if the controller stops responding.
- **Button (`Request fast updates`):** Asks the grill to send its status every 5 seconds for the next 5 minutes. It works only while the grill is on, and only with the `wss` protocol.
- **Sensor (`Firmware version`, `Controller uptime`, `Controller free memory`):** Information for finding problems. It is updated less often than the state of the grill.
- **Switch (`Module power`):** Turns the grill off. When the grill is off, the switch stays available and shows `off`.
- **Switch (`Prime`):** Runs the auger primer motor, on models that support it.

### Actions

- **`pitboss.clear_notification`:** Dismisses or resets (with `reset: true`) one or more active notifications while the grill is connected, on grills whose control board supports `clear-notification` (no currently catalogued models expose this command yet).
- **`pitboss.set_grill_password`:** Sets the grill's connection password. It also saves the password in Home Assistant, so that the two are always the same.
- **`pitboss.start_grill`:** Lights the grill remotely. It works only if you enable "Allow starting the grill remotely" in the integration options. It does not work if the grill is already on, is disconnected, or reports an error such as an empty hopper. Prepare the grill before you light it: open the lid, and make sure that there are no unburned pellets in the burn pot.

<!-- ha-marketplace:exclude-start -->
## Installation

**Requires Home Assistant 2026.11.0 or newer.** The Marketplace checks this for you. A
manual installation does not. On an older version, you get one of these errors:

- **Before 2026.9.0**, the integration does not load. The error is
  `ModuleNotFoundError: probatio`. Home Assistant includes this library only from
  2026.9.0.
- **On 2026.9 and 2026.10**, the integration loads, but the grill thermostat does not
  work. The error is `AttributeError: _attr_temperature_unit`. The thermostat needs
  a feature that Home Assistant added in 2026.11.0.

### Home Assistant Marketplace

[![Open your Home Assistant instance and open a repository in the Marketplace.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=dknowles2&repository=ha-pitboss&category=integration)

PitBoss is in the official catalog. Click the badge above, or open **Settings** →
**Marketplace** in Home Assistant, search for **PitBoss**, and select **Install**.

### Manual

1. Open the folder that contains your Home Assistant configuration (the folder with `configuration.yaml`).
1. If there is no `custom_components` folder there, create it.
1. In the `custom_components` folder, create a new folder called `pitboss`.
1. Download _all_ the files from the `custom_components/pitboss/` folder in this repository.
1. Put the files you downloaded in the new `pitboss` folder.
1. Restart Home Assistant.
1. In Home Assistant go to **Settings** → **Devices & services**, click **Add integration**, and search for **PitBoss**.
<!-- ha-marketplace:exclude-end -->

## Configuration is done in the UI

[![Open your Home Assistant instance and start setting up a new integration.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=pitboss)

Turn on your grill. Home Assistant should find it automatically over Bluetooth. During
setup, you choose your exact grill model, because the integration needs it to
communicate with the grill. You do not need a PitBoss account.

If Home Assistant does not find your grill, you can add it manually with its device ID.
You then choose your exact model, enter a password if the grill has one, and choose
how to connect: Bluetooth (`ble`), the vendor's relay server (`wss`), a direct HTTP
connection (`local`), or a direct TCP socket (`socket`). For `local` and `socket`, you
also enter the grill's network address. See [Connection protocols](#connection-protocols)
for the differences.

To change the model, password, or connection protocol later, use the integration's
"Reconfigure" option. You do not need to remove the integration and add it again.

If the grill starts to reject your password, the integration asks you to enter it again.
If the grill was working before, the integration first tries again for a few minutes,
because a grill that has just restarted can reject the correct password for a short time.
With `wss`, `local`, or `socket`, the integration checks your new password with the grill.
If the grill is off or uses Bluetooth, the integration saves the password and checks it
the next time it connects.

## Contributions are welcome!

If you want to contribute to this please read the [Contribution guidelines](CONTRIBUTING.md)

***

[pitboss]: https://github.com/dknowles2/ha-pitboss
[commits-shield]: https://img.shields.io/github/commit-activity/y/dknowles2/ha-pitboss.svg?style=for-the-badge
[commits]: https://github.com/dknowles2/ha-pitboss/commits/main
[license-shield]: https://img.shields.io/github/license/dknowles2/ha-pitboss.svg?style=for-the-badge
[maintenance-shield]: https://img.shields.io/badge/maintainer-David%20Knowles%20%40dknowles2-blue.svg?style=for-the-badge
[releases-shield]: https://img.shields.io/github/release/dknowles2/ha-pitboss.svg?style=for-the-badge
[releases]: https://github.com/dknowles2/ha-pitboss/releases
