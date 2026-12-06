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
| Room control | `Room control status` | sensor | `off`, `active` or `paused`, with the reason and each zone's advice in its attributes. |
| Room control | `Suggested set-point` | sensor | The aircon set-point room control suggests, or the current one when it suggests no change. While the status reads `active`, room control sends it. |
| Room control | `<zone> suggested damper` | sensor | The damper room control suggests for the zone, or the current one when it suggests no change. While the status reads `active`, room control sends it. Only for zones with a room sensor. |
| Room control | `<zone> target temperature` | number | The zone's target, 16-30 °C in 0.5 °C steps. Only for zones with a room sensor. |

The climate entity offers the modes and fan speeds the aircon reports. The aircon has one set-point and one mode for the whole house.

## Room control

Room control uses a temperature sensor in each room to decide each zone's damper. Rooms short of their target (too warm when cooling, too cool when heating) get more air, and rooms past it get less. If dampers alone can't get a room to its target, it nudges the aircon's single set-point a degree at a time, and moves it back once every room is satisfied.

**With the `Room control` switch on, it moves the zone dampers and the aircon's set-point.** Dampers go first: the set-point only moves once a room is still short with its damper fully open. Each damper it sends is a multiple of 5%, and each set-point a whole degree. It never turns a zone or the aircon on or off, and never changes the mode or fan speed. Turning the switch off puts the set-point back where it started, if room control had moved it, and then stops all changes. With the switch off it still shows what it would do, in the suggested damper, suggested set-point and status sensors, and sends nothing.

### Set it up

1. Go to **Settings > Devices & services > airtouch2plus > Configure**.
2. On the first page, pick a room temperature sensor and a target for each zone you want controlled. A zone with no sensor isn't controlled. Each controlled zone gets a `<zone> suggested damper` sensor and a `<zone> target temperature` number.
3. On the second page, set the tuning. The defaults suit most homes; see [the tuning reference](docs/room-control.md).
4. Turn on the `Room control` switch.

The suggestions update every minute and whenever a room sensor changes, with the switch on or off. Turning the switch on changes the status from `off` to `active`, or `paused` with the reason. After a restart, reload or reconnect it reads `paused` with `waiting_for_status` until the controller sends a fresh status, which can take up to 4 minutes, and nothing is sent before then. While paused, nothing is sent: no damper and no set-point.

### How the dampers move

- Each zone gets at most one damper change every 5 minutes by default (the minimum time between damper changes in the tuning), except when the airflow floor opens it (see [Limits](#limits)).
- One change can move a damper several 5% steps at once.
- If you change a controlled zone's damper on the console or the app while the switch is on, room control leaves that zone alone for an hour by default (the "manual change wins for" setting), then carries on from where you left it. A restart or reload of the integration ends the hold early, and so does saving any setting other than a zone target. Turning the switch off also ends it.
- A zone whose room sensor is unavailable, or quiet for too long, is left alone. The other zones carry on.

Change a target from the `<zone> target temperature` number, a dashboard, an automation or a schedule. It shows the same value as the Configure screen, and a change takes effect at once. Any other Configure change reloads the integration, which reconnects to the controller.

### How the set-point moves

- The starting point is the aircon's set-point when you turn the switch on. It is kept across a restart, unless the set-point was changed while Home Assistant was down (a set-point room control sent that lands meanwhile doesn't count).
- A room is short when its damper is fully open and it is still more than 0.5 °C too warm (cooling) or too cool (heating). Once a room has been short for 10 minutes, room control moves the set-point 1 °C: down when cooling, up when heating. The next move waits another 10 minutes.
- It never moves further from the starting point than the "furthest the set-point may move" setting (3 °C by default).
- Once every room has been more than 0.5 °C past its target the comfortable way (cooler when cooling, warmer when heating), with its damper near the lowest setting, for 20 minutes, it moves back towards the starting point. A damper also counts as near the lowest setting if the airflow floor (see [Limits](#limits)) needs it that high, given the dampers of the other zones that are on. While any room is within 0.5 °C of its target, the set-point doesn't move back: what that means for comfort is in the [comfort band](docs/room-control.md#comfort-band).
- The aircon occasionally ignores a command. If its status doesn't show the new set-point, room control sends it again a minute later, up to 3 times in all, then logs one warning and stops sending it. Its next move, when the wait is up, is one step from the set-point the aircon shows.
- If you change the set-point yourself while the switch is on, that becomes the new starting point, and room control leaves the set-point alone for the "manual change wins for" time (an hour by default). A change to the set-point room control sent within 5 minutes of its last send counts as its own: the controller's status can't tell the two apart. After the connection drops, the 5 minutes start again from the first status the controller sends once it's back, so a set-point sent just before the connection dropped is still room control's own.
- Turning the aircon off doesn't put the set-point back: while the aircon is off, room control leaves it as it is. The aircon starts at room control's set-point next time, and room control moves it back towards the starting point as above, once every room is satisfied. Turning the switch off does put it back, aircon on or off.
- Turning the switch off sends the starting point back to the aircon once, if room control had moved it. If a set-point room control sent lands after you switch off, the starting point is sent back after it. If the controller is disconnected at the time, it is sent once the connection is back and a fresh status has arrived, unless you change the set-point first. A restart of Home Assistant meanwhile doesn't lose it.
- With the switch off, these moves show as suggestions in the `Suggested set-point` sensor and nothing is sent.

### Limits

- One set-point and one mode serve the whole house. If one room needs heating and another cooling, room control can't satisfy both. It works within the aircon's current mode.
- It works in cool and heat, and in auto once the aircon has picked cooling or heating. In dry, fan, or auto before it picks, it pauses.
- It never suggests a damper below the lowest damper setting (30% by default). If the zones that are on add up to less than 100% between them, it opens the controlled zones further, to protect the aircon. It keeps opening the zone it already holds open, rather than switching zones as the rooms change. This doesn't wait for the minimum time between damper changes, so a zone can change again within a minute.
- The suggestions and status cover the first aircon the controller reports.

### Paused

With the switch on, the status shows `paused`, with a `reason` attribute, when it can't control any zone:

- `disconnected`: the controller connection is down.
- `aircon_off`: the aircon is off.
- `mode_not_served`: the aircon is in dry, fan, or auto before it has picked cooling or heating.
- `zone_off`: every controlled zone is off.
- `sensor_stale`: every controlled zone's room sensor is unavailable, unknown or not a number, or hasn't reported for 6 hours (adjustable up to 24 hours in the tuning).
- `manual_hold`: every controlled zone's damper was changed by hand within the "manual change wins for" time.
- `waiting_for_status`: after a restart, reload or reconnect, until the controller sends a fresh status (up to 4 minutes after a restart).
- `no_rooms`: no zone can be controlled, for different reasons, or no zone has a room sensor.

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
