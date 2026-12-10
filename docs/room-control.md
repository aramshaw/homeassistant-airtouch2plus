# Room control guide

Everything about room control: how it works, how to set it up, a template dashboard, how it moves the dampers and the set-point, its limits, the tuning settings and the reasons its sensors show. The entities it adds are listed in the [README](../README.md#what-you-get).

Each rule is written once, in the section that owns it. The numbers in the rules are the defaults; each one is a [tuning](#tuning) setting.

## How it works

The overview, including the dampers-first order and what room control never touches, is in the README's [Room control](../README.md#room-control) section. In more detail:

- Its suggestions show in the `<zone> suggested damper`, `Suggested set-point` and `Room control status` sensors, switch on or off. With the switch off, nothing is sent.
- Turning the switch off stops all changes. What happens to the set-point is under [How the set-point moves](#how-the-set-point-moves).
- A room sensor is stale when it is unavailable, unknown or not a number, or hasn't reported for 6 hours (adjustable from 60 seconds to 24 hours). A zone with a stale sensor is left alone, and the other zones carry on.

## Setup

The steps are in the README's [quick setup](../README.md#quick-setup).

The suggestions update every minute and whenever a room sensor changes, with the switch on or off. Turning the switch on changes the status from `off` to `active`, or `paused` with the reason. After a restart, reload or reconnect it reads `paused` with `waiting_for_status` until the controller sends a fresh status, which can take up to 4 minutes, and nothing is sent before then. While paused, nothing is sent: no damper and no set-point.

Change a target from the `<zone> target temperature` number, a dashboard, an automation or a schedule. It shows the same value as the Configure screen, and a change takes effect at once. Any other Configure change reloads the integration, which reconnects to the controller. A zone's target defaults to 22 °C.

## Dashboard

[dashboard.yaml](dashboard.yaml) is a template dashboard for room control. It uses Home Assistant's built-in cards only.

To add it:

1. Go to **Settings > Dashboards > Add dashboard**, pick **New dashboard from scratch**, name it and open it.
2. Select the pencil to edit it, then the three-dot menu and **Raw configuration editor**.
3. Replace everything in the editor with the contents of `dashboard.yaml`.
4. Replace the placeholders (below) and save.

Replace the placeholders with find and replace, in this order: the room sensor IDs contain the zone placeholders, so they go first. Your entity IDs are under **Settings > Devices & services > Entities**.

| Placeholder | Replace with | Example |
|---|---|---|
| `sensor.zone_1_room_temperature`, `sensor.zone_2_room_temperature` | Each zone's room temperature sensor. | `sensor.bedroom_temperature` |
| `sensor.outside_temperature` | An outside temperature sensor. If you don't have one, delete its card. | `sensor.backyard_temperature` |
| `ac_aircon` | The aircon's name as it appears in its entity IDs: its climate entity ID without `climate.`. | `climate.ac_house` gives `ac_house` |
| `zone_1`, `zone_2` | The zones with a room sensor, as they appear in their entity IDs: the zone's fan entity ID after the aircon's name. | `fan.ac_house_bedroom` gives `bedroom` |
| `zone_3` | A zone without a room sensor, as for the zones above. | `fan.ac_house_laundry` gives `laundry` |
| `Zone 1`, `Zone 2`, `Zone 3` | The zone names shown in the headings. | `Bedroom` |

The template's entity IDs follow Home Assistant 2026.4 and later, which puts the aircon's name in front of every entity ID. An install set up before Home Assistant 2026.4 may have some entities without the aircon's name in front, such as `select.favourite` or `fan.bedroom`. Entities added since, such as the `<zone> off target` sensors, have it. If the aircon's device has an area, its name may be in front too. So check each ID in the entity list as you replace the placeholders, and fix any that differ by hand. The same goes if you renamed the aircon or a zone.

To add or remove zones:

- **Rooms:** each zone with a room sensor has a block: a heading, a zone tile and a target tile. Copy a block for each extra zone, or delete one you don't need. Add or remove the zone's `<zone> off target` sensor in the graph as well.
- **Other zones:** one zone tile per zone without a room sensor. Copy it for each, or delete the section.
- The zone table needs no editing: it lists every controlled zone.

What each part shows:

- **Aircon:** the `TCP connection` badge, the `Room control` switch (tap to turn it on or off) beside `Room control status` with its reason, the aircon with its modes, set-point and fan speed, `Favourite`, and an optional outside temperature.
- **Rooms:** for each zone, the room temperature and the suggested damper with the zone's status in the heading, the zone tile (tap to turn the zone on or off, and its speed is the damper) and the zone's target.
- **Other zones:** the zone tile, as above.
- **Room control:** `Suggested set-point` with its reason and the starting set-point (`baseline`), a table of each zone's status, reason, damper and suggested damper, with ➜ marking a suggested change, and a 24-hour graph of each zone's `<zone> off target` sensor with the aircon's set-point and temperature. How to read the graph is under [Tuning](#tuning). What the reasons mean is under [Reasons](#reasons).

## How the dampers move

- Room control works out each damper in steps of the damper step setting (5% by default, and always a multiple of 5). It never suggests a damper below the lowest damper setting (30% by default), rounded up to the damper step.
- Every damper it suggests or sends is a multiple of 5%, the controller's step. It is never below 5%, even with the lowest damper setting at 0: a 0% damper may close the zone, and room control never turns a zone off.
- With the switch on, each zone gets at most one damper change every 5 minutes (the minimum time between damper changes). Only a change that is sent counts. The [airflow floor](#airflow-floor) is the one exception.
- One change can move a damper several 5% steps at once.
- A room within the deadband (0.3 °C either side of its target) gets no damper change from its own temperature.
- A damper you change by hand: see [Manual changes](#manual-changes).

### Airflow floor

If the zones that are on add up to less than 100% between them, room control opens the controlled zones further, to protect the aircon. It opens the zone it already holds open first, rather than switching zones as the rooms change, otherwise the one furthest from its target. A zone stops being the held-open one once its damper is back at the lowest damper setting.

This overrides the deadband and doesn't wait for the minimum time between damper changes: with the switch on it is sent straight away, so a zone can change again within a minute.

Without a spill zone, the extra air goes into a room that may already be at its target, and that room ends up too cool (cooling) or too warm (heating). A spill zone gives that air somewhere else to go:

- Pick it in the tuning settings: any zone, with a room sensor or not, such as a hallway or living area that can take extra air. It is "No spill zone" until you pick one.
- While it is on, the airflow floor opens the spill zone first, up to fully open, and only then the controlled zones as above.
- A spill zone without a room sensor goes back to its own damper once the floor no longer needs the extra air, while the switch is on and the zone is on. Room control only ever adds the floor's opening to it. Its own damper is kept until the zone shows it again: with the switch off, and across a restart or reload, unless its damper was changed meanwhile. If the zone's next status doesn't show the damper sent, it is sent again. If you change its damper by hand, that becomes its own damper, and with the switch on room control leaves it alone for the "manual change wins for" time.
- If you pick another spill zone, or none, while the floor holds one open, the old one goes back to its own damper the same way: once the switch is on, a fresh status has arrived and the zone is on, and again if it didn't take. If its damper was changed in the meantime, it keeps that one.
- While the spill zone is off, or within that time, the floor opens the controlled zones as it would without one.

While the floor is opening dampers, the set-point can also move past where it started: see [How the set-point moves](#how-the-set-point-moves).

## How the set-point moves

- The starting point is the aircon's set-point when you turn the switch on. It is kept across a restart, unless the set-point was changed while Home Assistant was down (a set-point room control sent that lands meanwhile doesn't count).
- A room is short when its damper is fully open and it is still more than 0.5 °C (the short threshold) too warm (cooling) or too cool (heating). Once a room has been short for 10 minutes, room control moves the set-point 1 °C: down when cooling, up when heating. Each move restarts the wait, so the next move waits another 10 minutes.
- It never moves further from the starting point than the "furthest the set-point may move" setting (3 °C by default), and never outside the aircon's own range.
- A room is satisfied when it is more than the short threshold past its target the comfortable way (cooler when cooling, warmer when heating), with its damper near the lowest damper setting. A room exactly at the threshold doesn't count. A damper also counts as near the lowest setting if the [airflow floor](#airflow-floor) needs it that high, given the dampers of the other zones that are on. Once every room has been satisfied for 20 minutes, room control moves the set-point one step back towards the starting point. What this means for comfort is under [Comfort band](#comfort-band).
- The relaxed move back: a second, slower path back towards the starting point, for when one room sits at its target and keeps the satisfied rule from firing. It only applies while the set-point is short of the starting point (below it when cooling, above it when heating) and no room is short. It waits twice the satisfied time (40 minutes by default) while all of these hold:
  - no room is more than the deadband (0.3 °C) too warm (cooling) or too cool (heating). A room at its target doesn't block it;
  - at least one room is cold: more than the short threshold past its target the comfortable way, with its damper at the lowest damper setting or one step above. A room the [airflow floor](#airflow-floor) holds further open doesn't count: the floor, not the set-point, is why it is cold.

  At the end of the wait comes the trend check, against the temperatures when the wait started: a cold room must be at least 0.3 °C further past its target (colder when cooling, warmer when heating), and no room 0.3 °C or more nearer short. The 0.3 °C is fixed, not a tuning setting. If the check passes, the set-point moves one step back towards the starting point, never past it (reason `relaxed_return`). If not, the next wait starts from there. Any set-point move, or a room going short or more than the deadband too warm (too cool), restarts the wait. This is what tells a cooling night, where the cold rooms keep getting colder, from a settled hot afternoon, where they hold steady.
- The lift: at the starting point or past it the comfortable way (warmer when cooling, cooler when heating), the set-point moves one more step that way (reason `spill_lift`) once all of these have held for the same 20 minutes:
  - every room is at its target or past it the comfortable way;
  - every room's damper is at or below 80%, so it has room to open as the air gets warmer (cooling) or cooler (heating). The 80% is fixed, not a tuning setting;
  - the [airflow floor](#airflow-floor) is opening dampers: the zones that are on add up to less than one damper step over the minimum total.

  The lift stops at the "furthest the set-point may move" limit. A room going short brings the set-point back down (up when heating) under the short rule above, one step each short time. The move back towards the starting point after a lift keeps the satisfied rule above, margin and all (the relaxed move back only applies short of the starting point); while the lift's conditions hold, the lift wins.
- The aircon occasionally ignores a command. If its status doesn't show the new set-point, room control sends it again a minute later, up to 3 times in all, then logs one warning and stops sending it. Its next move, when the wait is up, is one step from the set-point the aircon shows.
- A change to the set-point room control sent within 5 minutes of its last send counts as its own: the controller's status can't tell the two apart. After the connection drops, the 5 minutes start again from the first status the controller sends once it's back, so a set-point sent just before the connection dropped is still room control's own. Any other change is yours: see [Manual changes](#manual-changes).
- Turning the aircon off doesn't put the set-point back: while the aircon is off, room control leaves it as it is. The aircon starts at room control's set-point next time, and room control moves it back towards the starting point as above: once every room is satisfied, or by the relaxed move back.
- Turning the switch off, aircon on or off, sends the starting point back to the aircon once, if room control had moved it. If a set-point room control sent lands after you switch off, the starting point is sent back after it. If the controller is disconnected at the time, it is sent once the connection is back and a fresh status has arrived, unless you change the set-point first. A restart of Home Assistant meanwhile doesn't lose it.
- With the switch off, these moves show as suggestions in the `Suggested set-point` sensor and nothing is sent.

## Manual changes

With the switch on:

- If you change a controlled zone's damper on the console or the app, room control leaves that zone alone for an hour (the "manual change wins for" setting), then carries on from where you left it. The same goes for the [spill zone](#airflow-floor).
- A zone's damper moving to the value room control sent counts as its own change. If the zone's next status shows another damper, the send didn't take, and a later change to that value is yours.
- If you change the set-point yourself, that becomes the new starting point, and room control leaves the set-point alone for the same time.
- A restart or reload of the integration ends a hold early, and so does saving any setting other than a zone target. Turning the switch off also ends it. With the setting at 0 there is no hold.

## Comfort band

The aircon's set-point moves in whole degrees, so when the set-point that would hold every room at its target lies between two, rooms can't all sit within the deadband. The two set-point rules in [How the set-point moves](#how-the-set-point-moves), short and satisfied, use the same margin, the short threshold, in opposite directions. Between the two, the set-point stays where it is, unless the relaxed move back (the second route back) finds a cold room getting colder. So once it has settled:

- Too warm when cooling (too cool when heating): a room more than the short threshold off target gets its damper opened fully, then a set-point move. Rooms stay within the short threshold on this side, apart from while a change takes effect, unless the set-point is already as far from the starting point as allowed.
- The comfortable way (cooler when cooling, warmer when heating): a room can end up further than the short threshold off target, with its damper at the lowest setting. One set-point serves every room, and it stays where the room that needs it most needs it. The room the airflow floor holds open can end up further off still.

While any room is within the short threshold of its target, the satisfied rule doesn't move the set-point back towards the starting point. On a mild evening, if the cold rooms keep getting colder, the [relaxed move back](#how-the-set-point-moves) moves it back a step at most once every twice the satisfied time (40 minutes by default). If they hold steady, it stays there until the rooms cool (or warm) further, or you turn the switch off.

The lift past the starting point needs no margin: rooms at their targets are enough. It only happens while the airflow floor is opening dampers, and then a room that goes short brings it back. So on a mild night with few zones on, the set-point can settle a degree or two past where you set it, with the rooms near their targets rather than the floor's room well past its.

## Limits

- One set-point and one mode serve the whole house. If one room needs heating and another cooling, room control can't satisfy both. It works within the aircon's current mode.
- It works in cool and heat, and in auto once the aircon has picked cooling or heating. In dry, fan, or auto before it picks, it pauses.
- The suggestions and status cover the first aircon the controller reports.

## Tuning

The second page of **Configure**. Each field there shows a short version of what it does. Times are in seconds unless marked otherwise. The rule each setting feeds is in the linked section.

To see what a change does, put the `<zone> off target` sensors ([README](../README.md#what-you-get)) on one history graph (the [template dashboard](#dashboard) has one). Each room is a line around zero. Cooling wants it at or below zero, heating at or above. A line that swings back and forth across zero points to dampers swinging. A line that stays on the wrong side of zero (above it when cooling, below it when heating) is a room not reaching its target. A line can sit well past zero on the comfortable side by design: see [Comfort band](#comfort-band).

| Setting | Default | What it does | When to change it |
|---|---|---|---|
| Cooling proportional gain (damper % per °C) | 10 | How far the damper moves per degree a room is off target, when cooling. | Dampers swing back and forth: lower it. Rooms are slow to come back to target: raise it. |
| Cooling integral gain (damper % per °C per second) | 0.02 | How fast the damper keeps moving while a room stays off target, when cooling. | Rooms overshoot their target: lower it. Rooms sit a little off target for a long time: raise it. |
| Heating proportional gain (damper % per °C) | 10 | As the cooling gain, when heating. | As the cooling gain, when heating. |
| Heating integral gain (damper % per °C per second) | 0.02 | As the cooling gain, when heating. | As the cooling gain, when heating. |
| Deadband (°C either side of the target) | 0.3 | How close to its target a room is left alone. [Dampers](#how-the-dampers-move). | Dampers change too often for small swings: widen it. You want rooms held closer to target: narrow it. |
| Minimum time between damper changes to a zone (seconds) | 300 | The wait between damper changes to one zone. [Dampers](#how-the-dampers-move). | Dampers swing back and forth, or rooms are slow to respond to a damper change: raise it. |
| Damper step (%) | 5 | The step room control works out dampers in: 5 to 25, in 5s. A step saved before 5s were required counts as the nearest multiple of 5 (at least 5). [Dampers](#how-the-dampers-move). | You want fewer, bigger damper changes: raise it (to 10, say). |
| Lowest damper setting (%) | 30 | The lowest damper room control suggests. [Dampers](#how-the-dampers-move). | A zone is too noisy at low airflow: raise it. |
| Minimum total damper across zones that are on (%) | 100 | The total the airflow floor keeps up. [Airflow floor](#airflow-floor). | Lower it only if you know your aircon copes with less airflow. |
| Spill zone | No spill zone | The zone the airflow floor opens first. [Airflow floor](#airflow-floor). | A room the floor holds open runs too cool (cooling) or too warm (heating): pick a zone that can take the extra air. |
| Ignore a room sensor that hasn't reported for (seconds) | 21600 (6 hours) | How long a sensor can stay quiet before it counts as stale. [How it works](#how-it-works). A saved 900, the old default, is read as the new default. | A room keeps pausing with `sensor_stale` while its sensor works (sensors that only report on change can be silent for hours): raise it. |
| A room is short when it is this far past its target, the wrong way (°C) | 0.5 | The short threshold: how far off target a room counts as short, satisfied, or cold for the relaxed move back. [Set-point](#how-the-set-point-moves), [Comfort band](#comfort-band). | Rooms run too warm (cooling) or too cool (heating) before the set-point moves: lower it. The set-point moves back and forth: raise it. |
| Move the set-point once a room has been short for (seconds) | 600 | How long a room must stay short before the set-point moves (or, with the switch off, a move is suggested). [Set-point](#how-the-set-point-moves). | Rooms are slow to respond to a set-point move, so the next move comes before the last one has worked: raise it, and the satisfied time with it. |
| Move the set-point back once every room has been satisfied for (seconds) | 1200 | How long every room must stay satisfied before the set-point moves back, the wait before each lift past the starting point, and half the relaxed move back's wait. [Set-point](#how-the-set-point-moves). | The set-point swings back and forth: raise it. The set-point stays off the starting point too long once rooms are comfortable: lower it. |
| Set-point step (°C) | 1 | How far each set-point move goes. | One-degree moves are too small to make a difference: raise it. |
| Furthest the set-point may move from where it started (°C) | 3 | The limit either side of the starting set-point. | A room stays short with the set-point at the limit (reason `at_limit`): raise it. You want the set-point kept closer to where you set it: lower it. |
| A manual change wins for (minutes) | 60 | How long a change you make by hand holds. [Manual changes](#manual-changes). | Room control takes back over too soon after you change something: raise it. |

The defaults for the short threshold (0.5 °C) and the short time (600 seconds) were 1.0 °C and 1200 seconds before set-point control ([#25](https://github.com/aramshaw/homeassistant-airtouch2plus/issues/25)). A value you saved is kept as it is. Saving the tuning page saves every value shown, so if you saved it before, it still holds 1.0 and 1200: change them there to use the new defaults.

## Reasons

### Paused

With the switch on, the `Room control status` sensor shows `paused`, with a `reason` attribute, when it can't control any zone:

- `disconnected`: the controller connection is down.
- `aircon_off`: the aircon is off.
- `mode_not_served`: the aircon is in dry, fan, or auto before it has picked cooling or heating.
- `zone_off`: every controlled zone is off.
- `sensor_stale`: every controlled zone's room sensor is [stale](#how-it-works).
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
- `airflow_floor`: the [airflow floor](#airflow-floor) raises the damper, or keeps it from dropping. `change_suggested` shows whether that moves it from the current setting.

Zone reasons when paused: `disconnected`, `aircon_off`, `mode_not_served`, `zone_off` (the zone is off), `sensor_stale` (the room sensor is [stale](#how-it-works)) and `manual_hold` (the zone's damper was changed by hand within the "manual change wins for" time).

### Set-point

The `Suggested set-point` sensor carries `reason`, `change_suggested` and `baseline` (the starting set-point). While the status reads `active`, it is the set-point room control is sending: it shows that value, with `change_suggested` true, until the aircon's status shows it. Its reasons:

- `room_short`: a room has been short long enough, so the set-point moves.
- `satisfied`: every room has been satisfied long enough, so the set-point moves back.
- `relaxed_return`: the set-point is short of the starting point, no room is more than the deadband too warm (cooling) or too cool (heating), and a cold room at a low damper has kept getting colder over the wait, so the set-point moves back a step (the relaxed move back).
- `spill_lift`: the airflow floor is opening dampers and every room is at its target or past it the comfortable way, with its damper at or below 80%, so the set-point moves past the starting point (the lift).
- `at_limit`: a room is short, or the lift is due, but the set-point is already as far from the starting point as allowed.
- `at_baseline`: every room is satisfied and the set-point is already at the starting point.
- `holding`: no move is due yet.
- `manual_hold`: with the switch on, the set-point was changed by hand within the "manual change wins for" time.
- `no_rooms`: no room can be used: each one is off or its sensor is stale.
- `disconnected`, `aircon_off`, `mode_not_served`: as for the status sensor.
