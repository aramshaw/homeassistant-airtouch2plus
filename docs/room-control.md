# Room control guide

Everything about room control: how it works, how to set it up, a template dashboard, how it moves the dampers and the set-point, its limits, the tuning settings and the reasons its sensors show. The entities it adds are listed in the [README](../README.md#what-you-get).

Each rule is written once, in the section that owns it. The numbers in the rules are the defaults; each one is a [tuning](#tuning) setting.

## How it works

The overview, including the dampers-first order and what room control never touches, is in the README's [Room control](../README.md#room-control) section. In more detail:

- Its suggestions show in the `<zone> suggested damper`, `Suggested set-point` and `Room control status` sensors, switch on or off. With the switch off, nothing is sent.
- Turning the switch off stops all changes: the dampers and the set-point stay as they are.
- A room sensor is stale when it is unavailable, unknown or not a number, or hasn't reported for 6 hours (adjustable from 60 seconds to 24 hours). A zone with a stale sensor is left alone, and the other zones carry on.

The room targets are the only targets. The set-point goes wherever it has to for the rooms to reach them, within a limit. The same rules serve cooling and heating:

| Step | Cooling | Heating |
|---|---|---|
| [Start](#the-start) | Set-point at the average room target, controlled dampers fully open | The same |
| A room past its target | Too cool: close its damper | Too warm: close its damper |
| A room short of its target | Too warm: open its damper | Too cool: open its damper |
| Every room past its target, dampers at their lowest | Raise the set-point 1 °C | Lower the set-point 1 °C |
| A room short of its target, damper fully open, no longer improving | Lower the set-point 1 °C | Raise the set-point 1 °C |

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
- **Room control:** `Suggested set-point` with its reason and the average room target (`average_target`), a table of each zone's status, reason, damper and suggested damper, with ➜ marking a suggested change, and a 24-hour graph of each zone's `<zone> off target` sensor with the aircon's set-point and temperature. How to read the graph is under [Tuning](#tuning). What the reasons mean is under [Reasons](#reasons).

## The start

A start opens the damper of every controlled zone that is on, and sets the aircon to the average room target. It happens, with the switch on, when:

- the aircon turns on;
- you turn the switch on while the aircon runs;
- the aircon changes between cooling and heating, including in auto.

The average covers the controlled zones that are on and have a usable room sensor, in whole degrees. A half goes the way that asks less of the aircon: 22.5 is 23 when cooling and 22 when heating. If no room is usable yet, the start waits for one.

A start ends any manual hold. It never turns a zone on, and never touches a zone without a room sensor. A Home Assistant restart, a reload or a reconnect while the aircon runs isn't a start: room control carries on from the dampers and set-point it finds.

## How the dampers move

- Room control works out each damper in steps of the damper step setting (5% by default, and always a multiple of 5). It never suggests a damper below the lowest damper setting (30% by default), rounded up to the damper step.
- Every damper it suggests or sends is a multiple of 5%, the controller's step. It is never below 5%, even with the lowest damper setting at 0: a 0% damper may close the zone, and room control never turns a zone off.
- With the switch on, each zone gets at most one damper change every 5 minutes (the minimum time between damper changes). Only a change that is sent counts. The [airflow floor](#airflow-floor) is the one exception.
- One change can move a damper several 5% steps at once. At the default gains a room 0.5 °C off target moves its damper from the lowest setting to fully open in about 40 minutes.
- When one damper closes, the other rooms get more air. Each room's damper follows its own sensor, so they correct for it.
- Zones without a room sensor are never adjusted (the [spill zone](#airflow-floor) aside). They count towards the airflow floor.
- A room within the deadband (0.3 °C either side of its target) gets no damper change from its own temperature.
- A damper you change by hand: see [Manual changes](#manual-changes).

### Airflow floor

If the zones that are on add up to less than 100% between them, room control opens the controlled zones further, to protect the aircon. It opens the zone it already holds open first, rather than switching zones as the rooms change, otherwise the one furthest from its target. A zone stops being the held-open one once its damper is back at the lowest damper setting.

This overrides the deadband and doesn't wait for the minimum time between damper changes: with the switch on it is sent straight away, so a zone can change again within a minute.

Without a spill zone, the extra air goes into a room that may already be at its target, and that room ends up too cool (cooling) or too warm (heating). A spill zone gives that air somewhere else to go:

- Pick it in the tuning settings: any zone, with a room sensor or not, such as a hallway or living area that can take extra air. It is "No spill zone" until you pick one.
- While it is on, the airflow floor opens the spill zone first, up to fully open, and only then the controlled zones as above.
- A spill zone without a room sensor goes back to its own damper once the floor no longer needs the extra air, while the switch is on and the zone is on. Room control only ever adds the floor's opening to it. Its own damper is kept until the zone shows it again: with the switch off, and across a restart or reload, unless its damper was changed meanwhile. If the zone's next status doesn't show the damper sent, it is sent again. If you change its damper by hand, that becomes its own damper, and with the switch on room control leaves it alone for the "a damper changed by hand wins for" time.
- If you pick another spill zone, or none, while the floor holds one open, the old one goes back to its own damper the same way: once the switch is on, a fresh status has arrived and the zone is on, and again if it didn't take. If its damper was changed in the meantime, it keeps that one.
- While the spill zone is off, or within that time, the floor opens the controlled zones as it would without one.

A damper the floor holds open counts as at its lowest for the set-point: see [How the set-point moves](#how-the-set-point-moves).

## How the set-point moves

Each move is 1 °C (the set-point step). Both rules use the same margin, the short threshold (0.5 °C). A room exactly at it doesn't count.

- **Easing off:** every room is more than the threshold past its target (too cool when cooling, too warm when heating) with its damper at the lowest damper setting. The set-point goes up when cooling, down when heating. A damper also counts as at its lowest if the [airflow floor](#airflow-floor) needs it that far open, given the other zones that are on.
- **Pushing harder:** a room is more than the threshold short of its target (too warm when cooling, too cool when heating), its damper is fully open, and it has stopped improving: it is less than 0.3 °C nearer its target than 75 minutes ago. The set-point goes down when cooling, up when heating. One such room is enough. The 75 minutes start again for a room when its target changes, when room control stops controlling it (the zone or the aircon turns off, say) and at a [start](#the-start). A lost connection or an unusable room sensor doesn't restart them, unless it lasts more than 15 minutes.
- **The wait:** after a move, the next one waits 75 minutes, in either direction. A house takes 30 to 60 minutes to feel a set-point move, so a shorter wait would send the next move before the last one shows, and the set-point would swing. The 75 minutes and the 0.3 °C are fixed, not tuning settings.
- **After a start:** when the aircon has just turned on, the first easing-off move doesn't wait. When it was already running and the [start](#the-start) changed its set-point, the rooms still feel the old one, so the start counts as a move and the next one waits. A start that leaves the set-point as it was doesn't count. A start that had to wait for a usable room or a fresh status after the aircon turned on still counts as the aircon having just turned on.
- **The limit:** never further from the average room target than the "furthest the set-point may move" setting (3 °C), and never outside the aircon's own range. The limit moves when you change a target. A set-point you set outside it stays there until a move back towards it is due.
- Rooms that are off or have a [stale](#how-it-works) sensor are left out.
- The aircon occasionally ignores a command. If its status doesn't show the new set-point, room control sends it again a minute later, up to 3 times in all, then logs one warning and stops sending it. Its next move, when the wait is up, is one step from the set-point the aircon shows.
- If the connection drops before the aircon shows the new set-point, room control sends it again once a fresh status shows it is still needed, and any wait after that move starts again from there. If the aircon shows another set-point by then, that is a [change by hand](#manual-changes), and it is kept.
- Turning the switch off, or the aircon, leaves the set-point where it is. The next start sets it to the average again.
- With the switch off, these moves show as suggestions in the `Suggested set-point` sensor and nothing is sent.

Pushing harder is slow on purpose. A ducted aircon usually works to its return air, which is often warmer than the rooms, so when heating it can idle at the average target while the rooms are still cold. The set-point then climbs a degree at a time, at least 75 minutes apart: from a cold start it can take four to six hours to reach the limit. If that is too slow, set it higher by hand: room control carries on from there.

## Manual changes

With the switch on:

- If you change a controlled zone's damper on the console or the app, room control leaves that zone alone for an hour (the "a damper changed by hand wins for" setting), then carries on from where you left it. The same goes for the [spill zone](#airflow-floor).
- A zone's damper moving to the value room control sent counts as its own change. If the zone's next status shows another damper, the send didn't take, and a later change to that value is yours.
- If you change the set-point yourself, room control carries on from it after 75 minutes, the same wait as after its own moves. The damper setting above doesn't change this. To take over fully, turn the switch off.
- A restart or reload of the integration ends a damper hold early, and so does saving any setting other than a zone target. A start or turning the switch off also ends it. With the setting at 0 there is no hold. The set-point's 75 minutes carry on across a restart or reload. If you change the set-point while Home Assistant is restarting, they start when it is back.

## Comfort band

The aircon's set-point moves in whole degrees, so when the set-point that would hold every room at its target lies between two, rooms can't all sit within the deadband. The set-point doesn't ease off while any room is within the short threshold of its target. One room stuck short with its damper fully open still pushes it. So once it has settled:

- Too warm when cooling (too cool when heating): a room more than the short threshold off target gets its damper opened fully, then a set-point move. Rooms stay within about the short threshold on this side, apart from while a change takes effect, unless the set-point is already at its limit.
- Past the target (cooler when cooling, warmer when heating): a room can end up further than the short threshold off target, with its damper at the lowest setting. One set-point serves every room, and it stays where the room that needs it most needs it. The room the airflow floor holds open can end up further off still.

In some houses and weather the set-point keeps going back and forth by one degree, at least 75 minutes apart, with the rooms within about 1.5 °C of their targets. A wider short threshold makes that less likely.

## Limits

- One set-point and one mode serve the whole house. If one room needs heating and another cooling, room control can't satisfy both. It works within the aircon's current mode.
- It works in cool and heat, and in auto once the aircon has picked cooling or heating. In dry, fan, or auto before it picks, it pauses.
- The suggestions and status cover the first aircon the controller reports.
- Room sensors should report at least every 15 minutes or so, or when the temperature changes. If they all report only once an hour, room control works on old readings: the dampers and rooms swing, and the set-point can keep moving back and forth by a few degrees, still at least 75 minutes apart.

## Tuning

The second page of **Configure**. Each field there shows a short version of what it does. Times are in seconds unless marked otherwise. The rule each setting feeds is in the linked section.

To see what a change does, put the `<zone> off target` sensors ([README](../README.md#what-you-get)) on one history graph (the [template dashboard](#dashboard) has one). Each room is a line around zero. Cooling wants it at or below zero, heating at or above. A line that swings back and forth across zero points to dampers swinging. A line that stays on the wrong side of zero (above it when cooling, below it when heating) is a room not reaching its target. A line can sit well past zero on the comfortable side by design: see [Comfort band](#comfort-band).

| Setting | Default | What it does | When to change it |
|---|---|---|---|
| Cooling proportional gain (damper % per °C) | 15 | How far the damper moves per degree a room is off target, when cooling. | Dampers swing back and forth: lower it. Rooms are slow to come back to target: raise it. |
| Cooling integral gain (damper % per °C per second) | 0.05 | How fast the damper keeps moving while a room stays off target, when cooling. | Rooms overshoot their target: lower it. Rooms sit a little off target for a long time: raise it. |
| Heating proportional gain (damper % per °C) | 15 | As the cooling gain, when heating. | As the cooling gain, when heating. |
| Heating integral gain (damper % per °C per second) | 0.05 | As the cooling gain, when heating. | As the cooling gain, when heating. |
| Deadband (°C either side of the target) | 0.3 | How close to its target a room is left alone. [Dampers](#how-the-dampers-move). | Dampers change too often for small swings: widen it. You want rooms held closer to target: narrow it. |
| Minimum time between damper changes to a zone (seconds) | 300 | The wait between damper changes to one zone. [Dampers](#how-the-dampers-move). | Dampers swing back and forth, or rooms are slow to respond to a damper change: raise it. |
| Damper step (%) | 5 | The step room control works out dampers in: 5 to 25, in 5s. A step saved before 5s were required counts as the nearest multiple of 5 (at least 5). [Dampers](#how-the-dampers-move). | You want fewer, bigger damper changes: raise it (to 10, say). |
| Lowest damper setting (%) | 30 | The lowest damper room control suggests. [Dampers](#how-the-dampers-move). | A zone is too noisy at low airflow: raise it. |
| Minimum total damper across zones that are on (%) | 100 | The total the airflow floor keeps up. [Airflow floor](#airflow-floor). | Lower it only if you know your aircon copes with less airflow. |
| Spill zone | No spill zone | The zone the airflow floor opens first. [Airflow floor](#airflow-floor). | A room the floor holds open runs too cool (cooling) or too warm (heating): pick a zone that can take the extra air. |
| Ignore a room sensor that hasn't reported for (seconds) | 21600 (6 hours) | How long a sensor can stay quiet before it counts as stale. [How it works](#how-it-works). A saved 900, the old default, is read as the new default. | A room keeps pausing with `sensor_stale` while its sensor works (sensors that only report on change can be silent for hours): raise it. |
| The set-point may move once rooms are this far off target (°C) | 0.5 | The short threshold, either way. [Set-point](#how-the-set-point-moves), [Comfort band](#comfort-band). | Rooms run too warm (cooling) or too cool (heating) before the set-point moves: lower it. The set-point moves back and forth: raise it. |
| Set-point step (°C) | 1 | How far each set-point move goes. | One-degree moves are too small to make a difference: raise it. |
| Furthest the set-point may move from the average room target (°C) | 3 | The limit either side of the average target. [Set-point](#how-the-set-point-moves). | A room stays off target with the set-point at the limit (reason `at_limit`): raise it. You want the set-point kept closer to the targets: lower it. |
| A damper changed by hand wins for (minutes) | 60 | How long room control leaves a damper you change by hand. It doesn't cover the set-point. [Manual changes](#manual-changes). | Room control takes a damper back too soon after you change it: raise it. |

A value you saved is kept as it is, and saving the tuning page saves every value shown. So if you saved it before a default changed, it still holds the old one. To use the new defaults, change these there:

| Setting | Old default | Default now | Changed in |
|---|---|---|---|
| Proportional gains | 10 | 15 | [#110](https://github.com/aramshaw/homeassistant-airtouch2plus/issues/110) |
| Integral gains | 0.02 | 0.05 | [#110](https://github.com/aramshaw/homeassistant-airtouch2plus/issues/110) |
| Short threshold | 1.0 °C | 0.5 °C | [#25](https://github.com/aramshaw/homeassistant-airtouch2plus/issues/25) |

## Reasons

### Paused

With the switch on, the `Room control status` sensor shows `paused`, with a `reason` attribute, when it can't control any zone:

- `disconnected`: the controller connection is down.
- `aircon_off`: the aircon is off.
- `mode_not_served`: the aircon is in dry, fan, or auto before it has picked cooling or heating.
- `zone_off`: every controlled zone is off.
- `sensor_stale`: every controlled zone's room sensor is [stale](#how-it-works).
- `manual_hold`: every controlled zone's damper was changed by hand within the "a damper changed by hand wins for" time.
- `waiting_for_status`: after a restart, reload or reconnect, until the controller sends a fresh status (up to 4 minutes after a restart).
- `no_rooms`: no zone can be controlled, for different reasons, or no zone has a room sensor.

### Zones

The `<zone> suggested damper` sensor, and each zone in the `Room control status` sensor's `zones` attribute, carry `status`, `reason`, `change_suggested`, `suggested_damper` and `current_damper`.

A zone's `status` is `active` while room control drives its damper, `paused` when it can't control the zone, and otherwise `advisory` while the switch is off or, with it on, while waiting for a fresh status after a restart, reload or reconnect.

Zone reasons when not paused:

- `started`: a [start](#the-start) opens the damper fully.
- `adjusted`: a damper change is suggested.
- `in_deadband`: the room is within the deadband of its target.
- `within_step`: the room is off target, but the damper it needs rounds to the current one.
- `rate_limited`: a damper change is due, but room control sent the zone a damper change within the minimum time between damper changes.
- `airflow_floor`: the [airflow floor](#airflow-floor) raises the damper, or keeps it from dropping. `change_suggested` shows whether that moves it from the current setting.

Zone reasons when paused: `disconnected`, `aircon_off`, `mode_not_served`, `zone_off` (the zone is off), `sensor_stale` (the room sensor is [stale](#how-it-works)) and `manual_hold` (the zone's damper was changed by hand within the "a damper changed by hand wins for" time).

### Set-point

The `Suggested set-point` sensor carries `reason`, `change_suggested` and `average_target` (the average room target). While the status reads `active`, it is the set-point room control is sending: it shows that value, with `change_suggested` true, until the aircon's status shows it. Its reasons:

- `started`: a [start](#the-start) sets the average room target.
- `easing_off`: every room is past its target with its damper at the lowest setting, so the set-point moves.
- `room_short`: a room is short of its target with its damper fully open and has stopped improving, so the set-point moves.
- `at_limit`: a move is called for, but the set-point is already as far from the average room target as allowed.
- `holding`: no move is called for, or it is waiting out the 75 minutes.
- `no_rooms`: no room can be used: each one is off or its sensor is stale.
- `disconnected`, `aircon_off`, `mode_not_served`: as for the status sensor.
