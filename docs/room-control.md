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
| Minimum total damper across zones that are on (%) | 100 | If the zones that are on add up to less, controlled zones are opened further, the one furthest from its target first. With the switch on this is sent straight away, without waiting for the minimum time between damper changes. |
| Ignore a room sensor that hasn't reported for (seconds) | 21600 (6 hours) | A sensor this quiet counts as stale and its zone is paused. Range 60 to 86400 (24 hours). Sensors that only report on change can be silent for hours. A sensor that is unavailable, unknown or not a number is stale straight away. A saved 900, the old default, is read as the new default. |
| A room is short when it is this far past its target, the wrong way (°C) | 1.0 | With its damper fully open, a room this far off target is short. |
| Move the set-point once a room has been short for (seconds) | 1200 | How long a room must stay short before a set-point move is suggested. |
| Move the set-point back once every room has been satisfied for (seconds) | 1200 | How long every room must stay at target, with its damper near the lowest setting, before a move back is suggested. |
| Set-point step (°C) | 1 | How far each suggested set-point move goes. |
| Furthest the set-point may move from where it started (°C) | 3 | The limit either side of the starting set-point. |
| A manual change wins for (minutes) | 60 | With the switch on, a zone whose damper is changed on the console or the app is left alone for this long. A restart or reload of the integration ends the hold early, and so does saving any setting other than a zone target. Turning the switch off also ends it. |

A zone's target defaults to 22 °C.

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

The `Suggested set-point` sensor carries `reason`, `change_suggested` and `baseline` (the starting set-point). Its reasons:

- `room_short`: a room has been short long enough, so a move is suggested.
- `satisfied`: every room has been satisfied long enough, so a move back is suggested.
- `at_limit`: a room is short, but the set-point is already as far from the starting point as allowed.
- `at_baseline`: every room is satisfied and the set-point is already at the starting point.
- `holding`: no move is due yet.
- `no_rooms`: no room can be used: each one is off or its sensor is stale.
- `disconnected`, `aircon_off`, `mode_not_served`: as for the status sensor.
