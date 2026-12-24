# AirTouch 2+ integration (aramshaw fork)

A Home Assistant integration for the Polyaire AirTouch 2+ ducted aircon controller. It talks to the controller over your local network, with no cloud.

It started as a fork of [nathanvdh's AirTouch 2+ integration](https://github.com/nathanvdh/homeassistant-airtouch2plus) to fix dropped connections. It then added a damper slider per zone, favourites, and optional room control: local automation that manages each room's temperature using that room's own sensor.

It is built on nathanvdh's integration and his [airtouch2 library](https://github.com/nathanvdh/airtouch2-python). The connection handling also draws on [slippery-carrot's AirTouch 2+ Enhanced](https://github.com/slippery-carrot/Airtouch2Plus-Home-Assistant-Integration). The library is bundled, so there is nothing else to install.

## Requirements

- Home Assistant 2026.11.0 or later.
- An AirTouch 2+ controller on the same local network as Home Assistant.

## Install

1. In Home Assistant's Marketplace (formerly HACS), find **Airtouch 2+ (aramshaw fork)** and download it.
2. Restart Home Assistant.
3. Go to **Settings > Devices & services > Add integration** and search for **airtouch2plus**.
4. Enter the controller's IP address or hostname.

The integration finds the aircon and its zones, and puts their entities on the aircon's device.

## Upgrading

From 0.4.x: each zone's controls move onto the aircon device. Entity IDs don't change, so dashboards and automations that use entities keep working. Automations that target a zone's device need updating. Room control stays off until you set it up.

## Room control

> [!NOTE]
> Room control is in active development. How it decides can change from one release to the next as it is tuned on real homes. Your saved settings are kept, but defaults and rules may change: each release's [changelog](CHANGELOG.md) entry says what changed and why. Feedback helps it improve. [Open an issue](https://github.com/aramshaw/homeassistant-airtouch2plus/issues) with what you expected, what it did, the `Room control status` reason and your tuning settings. Leave out IP addresses, hostnames and household data.

Room control is optional. You don't need room sensors to use this integration: without them it works like any AirTouch 2+ integration, with the aircon, zones, dampers, favourites and the console temperature. Room control does nothing until you pick a sensor for a zone and turn on the `Room control` switch, which is off after install or upgrade. The switch, `Room control status` and `Suggested set-point` still appear; with the switch off they only show suggestions.

Room control uses a temperature sensor in each room to manage that room's temperature. The room targets are the only targets. When the aircon turns on, it opens the dampers and sets the aircon to the average room target. Rooms past their target (too cool when cooling, too warm when heating) then get less air. If every room is past its target with its damper at the lowest setting, it eases the aircon's single set-point off a degree. If a room is still short of its target with its damper fully open and has stopped improving, it pushes the set-point a degree harder. Cooling and heating work the same way.

With the `Room control` switch on, it sends the dampers and the set-point. With it off, it only suggests. It never turns a zone or the aircon on or off, and never changes the mode or fan speed.

### Quick setup

1. Go to **Settings > Devices & services > airtouch2plus > Configure**.
2. On the first page, pick a room temperature sensor and a target for each zone you want controlled. A zone with no sensor isn't controlled.
3. On the second page, leave the tuning at its defaults. They suit most homes.
4. Turn on the `Room control` switch.

How it decides, its limits, every tuning setting and when to change it, and what each status reason means: the [room control guide](docs/room-control.md).

To see what it is doing, paste in the [template dashboard](docs/room-control.md#dashboard).

## What you get

`<zone>` is the zone's name from the controller. Until the name arrives it shows as `Group <n>`.

In Home Assistant's entity lists, `TCP connection`, `TCP connection uptime`, `Room control`, `Room control status` and `Suggested set-point` show with the device name in front, for example `AC <aircon name> Room control`. The others show as listed.

| Area | Entity | Type | What it does |
|---|---|---|---|
| Aircon | `AC <aircon name>` | climate | On/off, mode, fan speed and set-point. The set-point moves in whole degrees; the current temperature shows in tenths. |
| Aircon | `Favourite` | select | Shows and activates the favourites saved on the controller. Unavailable if there are none. |
| Aircon | `Console <n> Temperature` | sensor | The temperature at each wall console. Appears once the controller reports it. |
| Zones | `<zone>` | fan | Turns the zone on and off. Its speed is the damper, in 5% steps. |
| Zones | `<zone> Damper` | number | Damper slider, 0-100% in 5% steps. Shows the setting while the zone is off, and moving it doesn't turn the zone on. |
| Connection | `TCP connection` | binary sensor | On while the integration is connected to the controller. |
| Connection | `TCP connection uptime` | sensor | Seconds since the current connection started. 0 while disconnected. |
| Room control | `Room control` | switch | Turns room control on or off. Off on a fresh install; kept across restarts. |
| Room control | `Room control status` | sensor | `off`, `active` or `paused`, with the reason and each zone's advice in its attributes. |
| Room control | `Suggested set-point` | sensor | The aircon set-point room control suggests, or the current one when it suggests no change. While the status reads `active`, room control sends it. |
| Room control | `<zone> suggested damper` | sensor | The damper room control suggests for the zone, or the current one when it suggests no change. While the status reads `active`, room control sends it. Only for zones with a room sensor. |
| Room control | `<zone> target temperature` | number | The zone's target, 16-30 °C in 0.5 °C steps. Only for zones with a room sensor. |
| Room control | `<zone> off target` | sensor | The room temperature minus the zone's target, in °C to 0.1: positive is warmer than the target, negative cooler, in any mode. Always in °C, as it is a difference. Updates with the suggestions, switch on or off. Unavailable while the room sensor is [stale](docs/room-control.md#how-it-works). Only for zones with a room sensor. |

The climate entity offers the modes and fan speeds the aircon reports. The aircon has one set-point and one mode for the whole house.

## Connection handling

- The integration keeps the connection alive, so the controller doesn't drop it when idle.
- If the controller drops off the network, the integration notices quickly and keeps reconnecting until it is back.
- During an outage every entity shows as unavailable, then recovers on its own. A command sent while disconnected fails with an error instead of being lost.
- A long outage doesn't fill the log. Reconnect attempts are logged at debug level, with an occasional summary warning. The loss and the recovery are each logged once.

## Troubleshooting

To turn on debug logging, add this to `configuration.yaml` and restart Home Assistant:

```yaml
logger:
  logs:
    custom_components.airtouch2plus: debug
    airtouch2: debug
```

The second line covers the bundled library, which handles the connection.

If room control shows `paused`, its `reason` attribute says why: see [Reasons](docs/room-control.md#reasons) in the guide.

To report a problem, open an issue with the integration version, the Home Assistant version, the controller model and the steps that cause it. Leave out IP addresses, hostnames and household data. Details: [CONTRIBUTING.md](CONTRIBUTING.md).

## Changelog

What changed in each release: [CHANGELOG.md](CHANGELOG.md). Releases are cut from `master`.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md).

## Licence

MIT for this fork's changes and the bundled library; see [LICENSE](LICENSE) and [NOTICE](NOTICE) for what it doesn't cover.
