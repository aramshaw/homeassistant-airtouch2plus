# Room control guide

Everything about room control: how it works, how to set it up, how it moves the dampers and the set-point, its limits, the tuning settings and the reasons its sensors show. The entities it adds are listed in the [README](../README.md#what-you-get).

## How it works

The overview, including the dampers-first order and what room control never touches, is in the README's [Room control](../README.md#room-control) section. In more detail:

- Each damper it sends is a multiple of 5%, and each set-point a whole degree.
- Its suggestions show in the `<zone> suggested damper`, `Suggested set-point` and `Room control status` sensors, switch on or off. With the switch off, nothing is sent.
- Turning the switch off stops all changes, after putting the set-point back if room control had moved it (see [How the set-point moves](#how-the-set-point-moves)).

## Setup

The steps are in the README's [quick setup](../README.md#quick-setup).

The suggestions update every minute and whenever a room sensor changes, with the switch on or off. Turning the switch on changes the status from `off` to `active`, or `paused` with the reason. After a restart, reload or reconnect it reads `paused` with `waiting_for_status` until the controller sends a fresh status, which can take up to 4 minutes, and nothing is sent before then. While paused, nothing is sent: no damper and no set-point.

Change a target from the `<zone> target temperature` number, a dashboard, an automation or a schedule. It shows the same value as the Configure screen, and a change takes effect at once. Any other Configure change reloads the integration, which reconnects to the controller. A zone's target defaults to 22 °C.

## How the dampers move

- Each zone gets at most one damper change every 5 minutes by default (the minimum time between damper changes in the tuning), except when the airflow floor opens it (see [Limits](#limits)).
- One change can move a damper several 5% steps at once.
- If you change a controlled zone's damper on the console or the app while the switch is on, room control leaves that zone alone for an hour by default (the "manual change wins for" setting), then carries on from where you left it. A restart or reload of the integration ends the hold early, and so does saving any setting other than a zone target. Turning the switch off also ends it.
- A zone whose room sensor is unavailable, or quiet for too long, is left alone. The other zones carry on.

## How the set-point moves

- The starting point is the aircon's set-point when you turn the switch on. It is kept across a restart, unless the set-point was changed while Home Assistant was down (a set-point room control sent that lands meanwhile doesn't count).
- A room is short when its damper is fully open and it is still more than 0.5 °C too warm (cooling) or too cool (heating). Once a room has been short for 10 minutes, room control moves the set-point 1 °C: down when cooling, up when heating. The next move waits another 10 minutes.
- It never moves further from the starting point than the "furthest the set-point may move" setting (3 °C by default).
- Once every room has been more than 0.5 °C past its target the comfortable way (cooler when cooling, warmer when heating), with its damper near the lowest setting, for 20 minutes, it moves back towards the starting point. A damper also counts as near the lowest setting if the airflow floor (see [Limits](#limits)) needs it that high, given the dampers of the other zones that are on. While any room is within 0.5 °C of its target, the set-point doesn't move back: what that means for comfort is in the [comfort band](#comfort-band).
- The aircon occasionally ignores a command. If its status doesn't show the new set-point, room control sends it again a minute later, up to 3 times in all, then logs one warning and stops sending it. Its next move, when the wait is up, is one step from the set-point the aircon shows.
- If you change the set-point yourself while the switch is on, that becomes the new starting point, and room control leaves the set-point alone for the "manual change wins for" time (an hour by default). A change to the set-point room control sent within 5 minutes of its last send counts as its own: the controller's status can't tell the two apart. After the connection drops, the 5 minutes start again from the first status the controller sends once it's back, so a set-point sent just before the connection dropped is still room control's own.
- Turning the aircon off doesn't put the set-point back: while the aircon is off, room control leaves it as it is. The aircon starts at room control's set-point next time, and room control moves it back towards the starting point as above, once every room is satisfied. Turning the switch off does put it back, aircon on or off.
- Turning the switch off sends the starting point back to the aircon once, if room control had moved it. If a set-point room control sent lands after you switch off, the starting point is sent back after it. If the controller is disconnected at the time, it is sent once the connection is back and a fresh status has arrived, unless you change the set-point first. A restart of Home Assistant meanwhile doesn't lose it.
- With the switch off, these moves show as suggestions in the `Suggested set-point` sensor and nothing is sent.

The times and margins above are the defaults. Each one is a [tuning](#tuning) setting.

## Comfort band

The aircon's set-point moves in whole degrees, so when the set-point that would hold every room at its target lies between two, rooms can't all sit within the deadband. The two set-point rules use the same margin, the short threshold (0.5 °C by default), in opposite directions:

- The set-point moves towards more cooling (or heating) when a room is more than the short threshold too warm (too cool when heating) with its damper fully open, for the short time.
- It moves back only when every room is more than the short threshold past its target the other way, with its damper near the lowest setting, for the satisfied time. A room exactly at the threshold doesn't count.

Between the two, the set-point stays where it is. So once it has settled:

- Too warm when cooling (too cool when heating): a room more than the short threshold off target gets its damper opened fully, then a set-point move. Rooms stay within the short threshold on this side, apart from while a change takes effect, unless the set-point is already as far from the starting point as allowed.
- The comfortable way (cooler when cooling, warmer when heating): a room can end up further than the short threshold off target, with its damper at the lowest setting. One set-point serves every room, and it stays where the room that needs it most needs it. The room the airflow floor holds open can end up further off still.

The set-point also doesn't move back towards the starting point while any room is within the short threshold of its target. On a mild evening it can stay there until the rooms cool (or warm) further. Turning the switch off sends the starting point back.

## Limits

- One set-point and one mode serve the whole house. If one room needs heating and another cooling, room control can't satisfy both. It works within the aircon's current mode.
- It works in cool and heat, and in auto once the aircon has picked cooling or heating. In dry, fan, or auto before it picks, it pauses.
- It never suggests a damper below the lowest damper setting (30% by default). If the zones that are on add up to less than 100% between them (the airflow floor), it opens the controlled zones further, to protect the aircon. It keeps opening the zone it already holds open, rather than switching zones as the rooms change. This doesn't wait for the minimum time between damper changes, so a zone can change again within a minute.
- The suggestions and status cover the first aircon the controller reports.

## Tuning

The second page of **Configure**. Each field there shows a short version of what it does. Times are in seconds unless marked otherwise.

| Setting | Default | What it does | When to change it |
|---|---|---|---|
| Cooling proportional gain (damper % per °C) | 10 | How far the damper moves per degree a room is off target, when cooling. | Dampers swing back and forth: lower it. Rooms are slow to come back to target: raise it. |
| Cooling integral gain (damper % per °C per second) | 0.02 | How fast the damper keeps moving while a room stays off target, when cooling. | Rooms overshoot their target: lower it. Rooms sit a little off target for a long time: raise it. |
| Heating proportional gain (damper % per °C) | 10 | As the cooling gain, when heating. | As the cooling gain, when heating. |
| Heating integral gain (damper % per °C per second) | 0.02 | As the cooling gain, when heating. | As the cooling gain, when heating. |
| Deadband (°C either side of the target) | 0.3 | A room this close to its target gets no damper change, unless the airflow floor needs one. | Dampers change too often for small swings: widen it. You want rooms held closer to target: narrow it. |
| Minimum time between damper changes to a zone (seconds) | 300 | With the switch on, a zone gets at most one damper change in this time. The airflow floor doesn't wait for it. | Dampers swing back and forth, or rooms are slow to respond to a damper change: raise it. |
| Damper step (%) | 5 | Room control works out dampers in steps of this size. A damper it suggests or sends is always a multiple of 5, the controller's step, whatever this setting is. | You want fewer, bigger damper changes: raise it (to 10, say). |
| Lowest damper setting (%) | 30 | No suggested damper goes below this, rounded up to the damper step. Room control never suggests or sends less than 5%, even with this set to 0: a 0% damper may close the zone, and room control never turns a zone off. | A zone is too noisy at low airflow: raise it. |
| Minimum total damper across zones that are on (%) | 100 | The airflow floor. If the zones that are on add up to less, controlled zones are opened further: the zone already held open for this first, otherwise the one furthest from its target. A zone stops being the held-open one once its damper is back at the lowest setting. With the switch on this is sent straight away, without waiting for the minimum time between damper changes. | Lower it only if you know your aircon copes with less airflow. |
| Ignore a room sensor that hasn't reported for (seconds) | 21600 (6 hours) | A sensor this quiet counts as stale and its zone is paused. Range 60 to 86400 (24 hours). A sensor that is unavailable, unknown or not a number is stale straight away. A saved 900, the old default, is read as the new default. | A room keeps pausing with `sensor_stale` while its sensor works (sensors that only report on change can be silent for hours): raise it. |
| A room is short when it is this far past its target, the wrong way (°C) | 0.5 | With its damper fully open, a room more than this far off target is short. It is also the margin every room needs past its target, the comfortable way, before the set-point moves back. See [Comfort band](#comfort-band). | Rooms run too warm (cooling) or too cool (heating) before the set-point moves: lower it. The set-point moves back and forth: raise it. |
| Move the set-point once a room has been short for (seconds) | 600 | How long a room must stay short before the set-point moves (or, with the switch off, a move is suggested). Each move restarts the wait. | Rooms are slow to respond to a set-point move, so the next move comes before the last one has worked: raise it, and the satisfied time with it. |
| Move the set-point back once every room has been satisfied for (seconds) | 1200 | How long every room must stay satisfied before the set-point moves back. A room is satisfied when it is more than the short threshold past its target the comfortable way, with its damper near the lowest setting. A damper also counts as near the lowest setting if the airflow floor needs it that high, given the dampers of the other zones that are on. | The set-point swings back and forth: raise it. The set-point stays off the starting point too long once rooms are comfortable: lower it. |
| Set-point step (°C) | 1 | How far each set-point move goes. | One-degree moves are too small to make a difference: raise it. |
| Furthest the set-point may move from where it started (°C) | 3 | The limit either side of the starting set-point. | A room stays short with the set-point at the limit (reason `at_limit`): raise it. You want the set-point kept closer to where you set it: lower it. |
| A manual change wins for (minutes) | 60 | With the switch on, a zone whose damper is changed on the console or the app is left alone for this long, and so is the set-point if you change it. A restart or reload of the integration ends the hold early, and so does saving any setting other than a zone target. Turning the switch off also ends it. 0 means no hold. | Room control takes back over too soon after you change something: raise it. |

The defaults for the short threshold (0.5 °C) and the short time (600 seconds) were 1.0 °C and 1200 seconds before set-point control ([#25](https://github.com/aramshaw/homeassistant-airtouch2plus/issues/25)). A value you saved is kept as it is. Saving the tuning page saves every value shown, so if you saved it before, it still holds 1.0 and 1200: change them there to use the new defaults.

## Reasons

### Paused

With the switch on, the `Room control status` sensor shows `paused`, with a `reason` attribute, when it can't control any zone:

- `disconnected`: the controller connection is down.
- `aircon_off`: the aircon is off.
- `mode_not_served`: the aircon is in dry, fan, or auto before it has picked cooling or heating.
- `zone_off`: every controlled zone is off.
- `sensor_stale`: every controlled zone's room sensor is unavailable, unknown or not a number, or hasn't reported for 6 hours (adjustable up to 24 hours in the tuning).
- `manual_hold`: every controlled zone's damper was changed by hand within the "manual change wins for" time.
- `waiting_for_status`: after a restart, reload or reconnect, until the controller sends a fresh status (up to 4 minutes after a restart).
- `no_rooms`: no zone can be controlled, for different reasons, or no zone has a room sensor.

### Zones

The `<zone> suggested damper` sensor, and each zone in the `Room control status` sensor's `zones` attribute, carry `status`, `reason`, `change_suggested`, `suggested_damper` and `current_damper`.

A zone's `status` is `active` while room control drives its damper, `paused` when it can't control the zone, and otherwise `advisory` while the switch is off or, with it on, while waiting for a fresh status after a restart, reload or reconnect.

Zone reasons when not paused:

- `adjusted`: a damper change is suggested.
- `in_deadband`: the room is within the deadband of its target.
- `within_step`: the room is off target, but the damper it needs rounds to the current one.
- `rate_limited`: a damper change is due, but room control sent the zone a damper change within the minimum time between damper changes.
- `airflow_floor`: the damper is raised, or kept from dropping, to keep the total across zones that are on up to the minimum. `change_suggested` shows whether that moves it from the current setting.

Zone reasons when paused: `disconnected`, `aircon_off`, `mode_not_served`, `zone_off` (the zone is off), `sensor_stale` (the room sensor is unavailable, unknown or not a number, or quiet for longer than the tuning allows) and `manual_hold` (the zone's damper was changed by hand within the "manual change wins for" time).

### Set-point

The `Suggested set-point` sensor carries `reason`, `change_suggested` and `baseline` (the starting set-point). While the status reads `active`, it is the set-point room control is sending: it shows that value, with `change_suggested` true, until the aircon's status shows it. Its reasons:

- `room_short`: a room has been short long enough, so the set-point moves.
- `satisfied`: every room has been satisfied (see the satisfied time in [Tuning](#tuning)) long enough, so the set-point moves back.
- `at_limit`: a room is short, but the set-point is already as far from the starting point as allowed.
- `at_baseline`: every room is satisfied and the set-point is already at the starting point.
- `holding`: no move is due yet.
- `manual_hold`: with the switch on, the set-point was changed by hand within the "manual change wins for" time.
- `no_rooms`: no room can be used: each one is off or its sensor is stale.
- `disconnected`, `aircon_off`, `mode_not_served`: as for the status sensor.
