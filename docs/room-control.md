# Room control reference

What room control is, how to set it up and its limits: [README](../README.md#room-control). This page lists the tuning settings and the reasons in the sensors' attributes.

## Tuning settings

The second page of **Configure**. Times are in seconds unless marked otherwise.

| Setting | Default | What it does |
|---|---|---|
| Cooling proportional gain (damper % per °C) | 10 | How far the damper moves per degree a room is off target, when cooling. |
| Cooling integral gain (damper % per °C per second) | 0.02 | How fast the damper keeps moving while a room stays off target, when cooling. |
| Heating proportional gain (damper % per °C) | 10 | As the cooling gain, when heating. |
| Heating integral gain (damper % per °C per second) | 0.02 | As the cooling gain, when heating. |
| Deadband (°C either side of the target) | 0.3 | A room this close to its target gets no damper change. |
| Minimum time between damper changes to a zone (seconds) | 300 | With the switch on, a zone gets at most one damper change in this time. The airflow floor (below) doesn't wait for it. |
| Damper step (%) | 5 | Suggested dampers are multiples of this. A damper room control sends is always a multiple of 5, whatever this setting is. |
| Lowest damper setting (%) | 30 | No suggested damper goes below this. Room control never suggests or sends less than 5%, even with this set to 0: a 0% damper may close the zone, and room control never turns a zone off. |
| Minimum total damper across zones that are on (%) | 100 | If the zones that are on add up to less, controlled zones are opened further: the zone already held open for this first, otherwise the one furthest from its target. A zone stops being the held-open one once its damper is back at the lowest setting. With the switch on this is sent straight away, without waiting for the minimum time between damper changes. |
| Ignore a room sensor that hasn't reported for (seconds) | 21600 (6 hours) | A sensor this quiet counts as stale and its zone is paused. Range 60 to 86400 (24 hours). Sensors that only report on change can be silent for hours. A sensor that is unavailable, unknown or not a number is stale straight away. A saved 900, the old default, is read as the new default. |
| A room is short when it is this far past its target, the wrong way (°C) | 0.5 | With its damper fully open, a room more than this far off target is short. |
| Move the set-point once a room has been short for (seconds) | 600 | How long a room must stay short before the set-point moves (or, with the switch off, a move is suggested). Each move restarts the wait. |
| Move the set-point back once every room has been satisfied for (seconds) | 1200 | How long every room must stay satisfied before the set-point moves back. A room is satisfied when it is more than the short threshold past its target the comfortable way (cooler when cooling, warmer when heating), with its damper near the lowest setting. A damper also counts as near the lowest setting if the minimum total damper needs it that high, given the dampers of the other zones that are on. See [Comfort band](#comfort-band). |
| Set-point step (°C) | 1 | How far each set-point move goes. |
| Furthest the set-point may move from where it started (°C) | 3 | The limit either side of the starting set-point. |
| A manual change wins for (minutes) | 60 | With the switch on, a zone whose damper is changed on the console or the app is left alone for this long, and so is the set-point if you change it. A restart or reload of the integration ends the hold early, and so does saving any setting other than a zone target. Turning the switch off also ends it. |

The defaults for the short threshold (0.5 °C) and the short time (600 seconds) were 1.0 °C and 1200 seconds before set-point control ([#25](https://github.com/aramshaw/homeassistant-airtouch2plus/issues/25)). A value you saved is kept as it is. Saving the tuning page saves every value shown, so if you saved it before, it still holds 1.0 and 1200: change them there to use the new defaults.

A zone's target defaults to 22 °C.

## Comfort band

The aircon's set-point moves in whole degrees, so when the set-point that would hold every room at its target lies between two, rooms can't all sit within the deadband. The two set-point rules use the same margin, the short threshold (0.5 °C by default), in opposite directions:

- The set-point moves towards more cooling (or heating) when a room is more than the short threshold too warm (too cool when heating) with its damper fully open, for the short time.
- It moves back only when every room is more than the short threshold past its target the other way, with its damper near the lowest setting, for the satisfied time. A room exactly at the threshold doesn't count.

Between the two, the set-point stays where it is. So once it has settled:

- Too warm when cooling (too cool when heating): a room more than the short threshold off target gets its damper opened fully, then a set-point move. Rooms stay within the short threshold on this side, apart from while a change takes effect, unless the set-point is already as far from the starting point as allowed.
- The comfortable way (cooler when cooling, warmer when heating): a room can end up further than the short threshold off target, with its damper at the lowest setting. One set-point serves every room, and it stays where the room that needs it most needs it. The room the airflow floor holds open can end up further off still.

The set-point also doesn't move back towards the starting point while any room is within the short threshold of its target. On a mild evening it can stay there until the rooms cool (or warm) further. Turning the switch off sends the starting point back.

## Reasons in the attributes

The `<zone> suggested damper` sensor, and each zone in the `Room control status` sensor's `zones` attribute, carry `status`, `reason`, `change_suggested`, `suggested_damper` and `current_damper`.

A zone's `status` is `active` while room control drives its damper, `paused` when it can't control the zone, and otherwise `advisory` while the switch is off or, with it on, while waiting for a fresh status after a restart, reload or reconnect.

Zone reasons when not paused:

- `adjusted`: a damper change is suggested.
- `in_deadband`: the room is within the deadband of its target.
- `within_step`: the room is off target, but the damper it needs rounds to the current one.
- `rate_limited`: a damper change is due, but room control sent the zone a damper change within the minimum time between damper changes.
- `airflow_floor`: the damper is raised, or kept from dropping, to keep the total across zones that are on up to the minimum. `change_suggested` shows whether that moves it from the current setting.

Zone reasons when paused: `disconnected`, `aircon_off`, `mode_not_served`, `zone_off` (the zone is off), `sensor_stale` (the room sensor is unavailable, unknown or not a number, or quiet for longer than the setting above) and `manual_hold` (the zone's damper was changed by hand within the "manual change wins for" time).

The `Room control status` sensor's own reason can also be `waiting_for_status` (after a restart, reload or reconnect, until the controller sends a fresh status) or `no_rooms`. The README's [Paused](../README.md#paused) list explains them.

The `Suggested set-point` sensor carries `reason`, `change_suggested` and `baseline` (the starting set-point). While the status reads `active`, it is the set-point room control is sending: it shows that value, with `change_suggested` true, until the aircon's status shows it. Its reasons:

- `room_short`: a room has been short long enough, so the set-point moves.
- `satisfied`: every room has been satisfied (see the satisfied setting above) long enough, so the set-point moves back.
- `at_limit`: a room is short, but the set-point is already as far from the starting point as allowed.
- `at_baseline`: every room is satisfied and the set-point is already at the starting point.
- `holding`: no move is due yet.
- `manual_hold`: with the switch on, the set-point was changed by hand within the "manual change wins for" time.
- `no_rooms`: no room can be used: each one is off or its sensor is stale.
- `disconnected`, `aircon_off`, `mode_not_served`: as for the status sensor.
