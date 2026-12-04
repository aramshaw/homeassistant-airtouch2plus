# AirTouch 2+ integration (aramshaw fork)

A Home Assistant integration for the Polyaire AirTouch 2+ ducted aircon controller. It talks to the controller over your local network, with no cloud. It adds reliable connection handling, a damper slider per zone, favourites, and room temperature control that uses your own room sensors.

It is built on [nathanvdh's AirTouch 2+ integration](https://github.com/nathanvdh/homeassistant-airtouch2plus) and his [airtouch2 library](https://github.com/nathanvdh/airtouch2-python). The connection handling also draws on [slippery-carrot's AirTouch 2+ Enhanced](https://github.com/slippery-carrot/Airtouch2Plus-Home-Assistant-Integration). The library is bundled, so there is nothing else to install.

## Requirements

- Home Assistant 2026.11.0 or later.
- An AirTouch 2+ controller on the same local network as Home Assistant.

## Install

1. In Home Assistant's Marketplace (formerly HACS), find **Airtouch 2+ (aramshaw fork)** and download it.
2. Restart Home Assistant.
3. Go to **Settings > Devices & services > Add integration** and search for **airtouch2plus**.
4. Enter the controller's IP address or hostname.

The integration finds the aircon and its zones, and puts their entities on the aircon's device.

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
| Room control | `Room control status` | sensor | `off`, `advisory` or `paused`, with the reason and each zone's advice in its attributes. |
| Room control | `Suggested set-point` | sensor | The aircon set-point room control suggests, or the current one when it suggests no change. |
| Room control | `<zone> suggested damper` | sensor | The damper room control suggests for the zone, or the current one when it suggests no change. Only for zones with a room sensor. |
| Room control | `<zone> target temperature` | number | The zone's target, 16-30 °C in 0.5 °C steps. Only for zones with a room sensor. |

The climate entity offers the modes and fan speeds the aircon reports. The aircon has one set-point and one mode for the whole house.

## Room control

Room control uses a temperature sensor in each room to decide each zone's damper. Rooms short of their target (too warm when cooling, too cool when heating) get more air, and rooms past it get less. If dampers alone can't get a room to its target, it nudges the aircon's single set-point a degree at a time, then moves it back once every room is satisfied.

**It is advisory only.** It shows what it would do, in the suggested damper, suggested set-point and status sensors, and sends nothing to the aircon. Dampers and the set-point change only when you change them. Use the suggestions to judge it against your own settings.

Planned: room control moving the dampers ([#24](https://github.com/aramshaw/homeassistant-airtouch2plus/issues/24)) and the set-point ([#25](https://github.com/aramshaw/homeassistant-airtouch2plus/issues/25)) when it is switched on.

### Set it up

1. Go to **Settings > Devices & services > airtouch2plus > Configure**.
2. On the first page, pick a room temperature sensor and a target for each zone you want controlled. A zone with no sensor isn't controlled. Each controlled zone gets a `<zone> suggested damper` sensor and a `<zone> target temperature` number.
3. On the second page, set the tuning. The defaults suit most homes; see [the tuning reference](docs/room-control.md).
4. Turn on the `Room control` switch.

The suggestions update every minute and whenever a room sensor changes, with the switch on or off. The switch changes the status from `off` to `advisory` or `paused`.

Change a target from the `<zone> target temperature` number, a dashboard, an automation or a schedule. It shows the same value as the Configure screen, and a change takes effect at once. Any other Configure change reloads the integration, which reconnects to the controller.

### How the set-point moves

- The starting point is the aircon's set-point when you turn the switch on. Changing the set-point yourself makes that the new starting point.
- A room is short when its damper is fully open and it is still more than 1 °C too warm (cooling) or too cool (heating). Once a room has been short for 20 minutes, it suggests moving the set-point 1 °C: down when cooling, up when heating.
- It never suggests more than 3 °C from the starting point.
- Once every room has been at its target, with its damper near the lowest setting, for 20 minutes, it suggests moving back towards the starting point.

### Limits

- One set-point and one mode serve the whole house. If one room needs heating and another cooling, room control can't satisfy both. It works within the aircon's current mode.
- It works in cool and heat, and in auto once the aircon has picked cooling or heating. In dry, fan, or auto before it picks, it pauses.
- It never suggests a damper below the lowest damper setting (30% by default). If the zones that are on add up to less than 100% between them, it suggests opening the controlled zones further, to protect the aircon.
- The suggestions and status cover the first aircon the controller reports.

### Paused

The status shows `paused`, with a `reason` attribute, when it can't advise on any zone:

- `disconnected`: the controller connection is down.
- `aircon_off`: the aircon is off.
- `mode_not_served`: the aircon is in dry, fan, or auto before it has picked cooling or heating.
- `zone_off`: every controlled zone is off.
- `sensor_stale`: every controlled zone's room sensor is unavailable, unknown or not a number, or hasn't reported for 6 hours (adjustable up to 24 hours in the tuning).
- `no_rooms`: no zone can be advised on, for different reasons, or no zone has a room sensor.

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

To report a problem, open an issue with the integration version, the Home Assistant version, the controller model and the steps that cause it. Leave out IP addresses, hostnames and household data. Details: [CONTRIBUTING.md](CONTRIBUTING.md).

## Changelog

What changed in each release: [CHANGELOG.md](CHANGELOG.md). Releases are cut from `master`.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md).

## Licence

MIT for this fork's changes and the bundled library; see [LICENSE](LICENSE) and [NOTICE](NOTICE) for what it doesn't cover.
