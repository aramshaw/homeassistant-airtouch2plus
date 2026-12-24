# Changelog

What changed for someone running this integration. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versions before 0.5.0: see the [GitHub releases](https://github.com/aramshaw/homeassistant-airtouch2plus/releases).

## [Unreleased]

## [0.6.5.3] - 2026-12-24

### Changed
- **Room control now works to your room targets only, and moves the aircon's set-point wherever they need it, the same way in cooling and heating** (#110). Before, it treated the set-point you started with as the place to go back to. On a cooling day with every room too cold and every damper at its lowest, it could sit at that set-point and do nothing (reason `at_baseline`) while the rooms kept getting colder. Now:
  - When the aircon turns on, the switch turns on or the aircon changes between cooling and heating, it opens the controlled dampers fully and sets the aircon to the average room target.
  - When every room is past its target with its damper at the lowest setting, the set-point moves a degree easier (up when cooling, down when heating).
  - When a room is short of its target with its damper fully open and has stopped improving, the set-point moves a degree harder.
  - Moves are at least 75 minutes apart, because the rooms take 30 to 60 minutes to feel one. The first easing-off move after the aircon turns on doesn't wait. A cold start where the aircon idles therefore climbs slowly.
  - The furthest-move limit (3 °C by default) is measured from the average room target.
  - A set-point lost because the connection dropped is sent again after the reconnect. A dropout or a sensor gap of up to 15 minutes doesn't restart the 75 minutes a room gets to improve. A new target for the room does.
- **Turning the Room control switch off now leaves the set-point where it is** (#110). Before, it sent the starting set-point back.
- **A set-point you change by hand is now kept for 75 minutes, then room control carries on from it** (#110). Before, it became the new starting point and was held for the "manual change wins for" time. That setting now covers dampers only, and its label says so. To take over fully, turn the switch off.
- **Dampers now react faster** (#110). A room 0.5 °C off target used to take about two hours to take its damper from the lowest setting to fully open; now it takes about 40 minutes. The default gains are 15 (was 10) and 0.05 (was 0.02), for cooling and heating. Tuning you saved is kept, and saving the tuning page saves every value shown. So if you saved it before, change the four gains there to use the new defaults.

### Removed
- **The two waits on the tuning page are gone** (#110): "Move the set-point once a room has been short for" and "Move the set-point back once every room has been satisfied for". The 75 minutes replaces them. Values you saved are ignored.
- **The `Suggested set-point` sensor's `baseline` attribute is gone, and `average_target` (the average room target) is new** (#110). If you use the template dashboard, change `baseline` to `average_target` in the suggested set-point tile. The reasons `satisfied`, `at_baseline`, `spill_lift` and `relaxed_return` are gone. `started` and `easing_off` are new. Automations that use the old ones need updating.

## [0.6.5.2] - 2026-12-10

### Changed
- **Room control now moves the set-point back towards where it started on a cooling night, even with one room at its target** (#100). Before, after a room went short and the set-point stepped down, it only moved back once every room was more than 0.5 °C past its target. One room sitting at its target kept the set-point low all night while other rooms ran 1 to 3 °C cold. Now a second, slower path moves it back a step (reason `relaxed_return`). It needs no room more than the deadband too warm, a room at or near its lowest damper more than 0.5 °C too cold and at least 0.3 °C colder than twice the satisfied time earlier (40 minutes by default), and no room 0.3 °C or more warmer. On a settled hot afternoon the cold room holds steady, so the set-point stays put as before. Heating works the same way, mirrored.
- **The README now says room control is in active development.** Its rules and defaults can change between releases as it is tuned on real homes, and the note asks for feedback through an issue.

## [0.6.5.1] - 2026-12-09

### Added
- **You can pick a spill zone for the airflow floor, and room control now lifts the set-point past where it started while the floor overcools** (#93). Before, when only a few zones were on and the rooms were at their targets, the airflow floor held a room's damper open to protect the aircon. That room got most of the air and ran a degree or more past its target for hours, while the aircon kept working to a set-point every room was already past. Now the tuning page has a Spill zone setting: the floor opens that zone first, and a spill zone without a room sensor goes back to its own damper once the extra air isn't needed. Its own damper is kept until the zone is back at it, with the switch off and across a restart or reload, and a zone you stop using as the spill zone goes back to its own damper too. While the spill zone is off, or with none picked, the floor works as before. And while the floor is opening dampers, every room is at its target or past it the comfortable way, and every room's damper is at or below 80%, room control moves the set-point a step warmer (cooling) or cooler (heating) every 20 minutes, up to the furthest-move limit, with the reason `spill_lift`. A room going short brings it back as usual, and turning the switch off still sends the starting set-point back.

### Fixed
- **A damper change you make to the value room control last sent now holds the zone, when that send didn't take** (#71). Before, room control treated any later move of the zone to that value as its own change, until the damper next changed. So if a send went through but the controller didn't apply it, for example because the zone turned off at the same moment, setting that damper by hand started no manual hold, and room control could move it away. Now, once a zone status after the send shows another damper, the send no longer counts, and your change to that value holds the zone for the "manual change wins for" time.
- **A zone's reason no longer reads `adjusted` while its suggested damper shows no change** (#72). Before, a damper step that wasn't a multiple of 5 let room control's working round differently from the damper it sends, so the dashboard could show `adjusted` with no change suggested. Now the damper step setting goes from 5 to 25 in 5s, and a step saved before that isn't a multiple of 5 counts as the nearest one (at least 5), so existing setups keep working and the reason reads `within_step`.
- **A zone-names reply that includes a zone the controller doesn't report no longer stops the other zones getting their names** (#43). Before, if the controller held a name for a zone it didn't list in its status, for example a slot for a zone that isn't installed, the zones after it kept their default "Group <n>" names and the names were asked for again every 30 seconds with the same result. Now that name is skipped, the rest are applied and the request stops.

### Changed
- **The README now says room control is optional, and has an Upgrading section.** Before, room control led the README and nothing said you could use the integration without room sensors, or that upgrading leaves room control off. Now the Room control section opens by saying it is optional and off until you pick a sensor and turn the switch on, and a new Upgrading section covers moving from 0.4.x: each zone's controls move onto the aircon device, entity IDs don't change, and automations that target a zone's device need updating.

## [0.6.5] - 2026-12-07

### Added
- **Each zone with a room sensor now has a `<zone> off target` sensor: the room temperature minus its target** (#86). Before, the only way to see how far a room was from its target was to compare the room sensor and the target by eye, and nothing could graph the gap. Now one history graph shows every room as a line around zero, in °C to 0.1: positive is warmer than the target, negative cooler, in any mode. It updates every minute and whenever the room sensor or the target changes, with the Room control switch on or off, and is unavailable while the room sensor is stale. Clearing a zone's sensor removes it, and mapping one again brings it back with the same entity ID.
- **A template dashboard for room control** (#87). Before, you had to build your own dashboard to see what room control was doing. Now you can paste one in and replace its placeholder names with your own. It uses Home Assistant's built-in cards only. It shows the aircon and the Room control switch and status, each room's temperature, damper and target, a table of every zone's status and suggested damper, and a 24-hour graph of each room's off target with the aircon's set-point. The room control guide's Dashboard section has the steps.

### Changed
- **Every room control tuning field on the Configure screen now has help text, and the docs are reorganised** (#84). Before, only one of the 16 tuning fields explained itself, and the room control rules were split between the README and the reference, partly written twice. Now each field says in a sentence or two what it does and when to change it, and the tuning page links to the room control guide. The README is a shorter front page, and the guide holds the full room control detail once, with a "when to change it" column for every setting.

## [0.6.4] - 2026-12-06

### Added
- **With the Room control switch on, room control now moves the aircon's set-point as well as the dampers** (#25). Before, it only suggested a set-point, so when the aircon's own reading was satisfied while a room was still warm, the dampers had nothing more to share out and the room stayed short. Now, once a room is still short with its damper fully open, room control sends the set-point a whole degree at a time, never further from where it started than the furthest-move setting (3 °C by default), and moves it back once every room is satisfied with its damper near the lowest setting. If the aircon's status doesn't show the new set-point, it is sent again a minute later, up to 3 sends in all, then one warning is logged and the next move starts from the set-point the aircon shows. If you change the set-point yourself while the switch is on, that becomes the new starting point and room control leaves the set-point alone for the "manual change wins for" time. Turning the switch off sends the starting set-point back once, if room control had moved it or a set-point it sent lands afterwards; if the controller is disconnected then, it goes once the connection is back, even after a restart of Home Assistant meanwhile. After a restart the starting point is kept, so room control's own move doesn't become it. Nothing is sent while room control is paused or waiting for a fresh status. The defaults also react sooner: a room is now short at 0.5 °C past its target (was 1.0) after 10 minutes (was 20). Tuning you saved is kept as it is, and saving the tuning page saves every value shown, so if you saved it before, change those two there to use the new defaults.

### Fixed
- **With only controlled zones open, room control now moves the set-point back once the rooms are satisfied, and stops swapping dampers between zones** (#75). Before, when the zones that are on couldn't reach the minimum total airflow at the lowest damper setting, room control held one zone's damper open, and that zone never counted as near the lowest setting. The set-point could stay below (cooling) or above (heating) where it started for hours, with the rooms well past their targets. It also switched the held-open zone back and forth as the rooms changed slightly, sending damper commands every few minutes. Now a damper counts as near the lowest setting if the airflow floor needs it that high, given the dampers of the other zones that are on, so the set-point moves back as usual. A damper open further than the floor needs still keeps the set-point where it is, and room control keeps holding open the same zone until its damper is back at the lowest setting.
- **Room control no longer moves the set-point back and forth between two degrees when the right one lies between them** (#76). Before, a room within the deadband of its target counted as satisfied, so the set-point moved back as soon as the rooms were at target, the warmest room went short again, and the set-point moved down again: every few hours, with the dampers swinging from fully open to the lowest setting each time. Now the set-point moves back only once every room is more than the short threshold (0.5 °C by default) past its target the comfortable way, the same margin a room needs to count as short. Once settled, rooms stay within the short threshold on the side that needs the aircon, and can end up further off than that the comfortable way. While any room is within the short threshold of its target the set-point doesn't move back, so on a mild evening it can stay off the starting point until the rooms move further from their targets or you turn the switch off. The comfort band is described in the room control reference.

## [0.6.3] - 2026-12-04

### Added
- **With the Room control switch on, room control now moves the zone dampers itself** (#24). Before, it only suggested damper settings and you had to apply them. Now each suggested change is sent to its zone as a multiple of 5%, and one change can move a damper several steps at once. A zone gets at most one change every 5 minutes by default, except when the zones that are on add up to less than the minimum total airflow: then room control opens controlled zones further straight away, so a zone can change again within a minute. It only ever sets dampers: it never turns a zone on or off, and the set-point stays a suggestion. Nothing is sent while the switch is off, or while the aircon is off, disconnected or in a mode room control doesn't serve. A room sensor that is unavailable pauses only its own zone. After a restart, reload or reconnect it waits for a fresh status from the controller first, which can take up to 4 minutes. If you change a controlled zone's damper on the console or the app while the switch is on, room control leaves that zone alone for the "manual change wins for" time. A restart or reload ends that hold early, and so does saving any setting other than a zone target. The Room control status sensor now reads active while it is driving the dampers, and paused with the reason (for example manual_hold or waiting_for_status) when it isn't. Turning the switch off stops all changes and ends any manual hold.

### Fixed
- **The integration's "Report an issue" and documentation links now go to this project** (#63). Before, "Report an issue" opened the upstream project's tracker, which can't act on reports for this fork, and the documentation link opened Home Assistant's page for the core AirTouch 2 integration. Now both open this repository.
- **Room control no longer pauses steady rooms whose sensor only reports on change** (#68). Before, a room sensor that stayed quiet for 15 minutes was paused as "sensor stale", and many battery sensors go quiet for an hour or two when the room is steady, so those rooms dropped out when control mattered most. Now a quiet sensor is only ignored after 6 hours (adjustable up to 24 hours), and a sensor that is unavailable or unknown is still ignored straight away. Saved settings that still hold the old 15 minute default pick up the new one. Any other value you saved is kept.

## [0.6.2] - 2026-12-04

### Added
- **Each room-controlled zone has a target temperature you can set from a dashboard or automation** (#54). Before, a zone's room control target could only be changed in the integration's Configure screen, and saving there reconnected to the controller. Now every zone with a room sensor has a `<zone> target temperature` number on the aircon device (16-30 °C, 0.5 °C steps). It shows the same value as the Configure screen and changes with it. Changing a target, from the number or the Configure screen, takes effect at once without reconnecting. Other Configure changes still reload the integration as before.

### Fixed
- **Clearing a zone's room sensor now removes its room control entities** (#56). Before, the zone's suggested damper sensor and target number stayed in Home Assistant as "no longer provided" until you deleted them. Now they are removed when the integration reloads, and come back with the same IDs if you map a sensor again.
- **Saving the room control settings no longer undoes a target set from the number while the settings were open** (#56, #59). Before, the form saved every zone's target as it first showed it, so a change from the number or a schedule was lost, including one made while the tuning page was open. Now a target you didn't edit in the form keeps its current value at the moment you save, and one you edited is saved.
- **Zones with the same name now both show in the Room control status sensor** (#48). Before, if two zones had the same name, only one of them appeared in the sensor's zones attribute and the other's advice was hidden. Now both appear, with the zone number added to the name, the same way the options screen labels them.

## [0.6.1] - 2026-12-03

### Added
- **Room control shows what it would do, without touching the aircon** (#23). Before, the room control settings had no visible effect. Now the aircon device has a Room control switch (off on a fresh install, kept across restarts), a `<zone> suggested damper` sensor for each zone with a room sensor, a Suggested set-point sensor and a Room control status sensor (off, advisory or paused, with the reason in its attributes). The suggestions update every minute and when a room sensor changes, whether the switch is on or off, so you can compare them with your own settings. Nothing is sent to the aircon: dampers and the set-point only change when you change them.

### Fixed
- **A harmless empty field in a controller message no longer drops the connection** (#26). Before, reading a zero-length field at the end of a message raised an error that reset the whole connection, so entities went briefly unavailable for nothing. Now the empty read is ignored and the connection stays up.
- **A long controller outage no longer floods the Home Assistant log** (#6). Before, every failed reconnect attempt wrote a warning, about one every 20 seconds, so a multi-hour outage filled the log and pushed out other integrations' messages. Now each attempt is only logged at debug level. A summary warning appears on every 6th attempt for the first 10 minutes, then about every 5 minutes. "Connection lost" and "connection restored" are logged as before.
- **Saving the room control zones no longer fails if a zone name arrives while the screen is open** (#36). Before, the first save after startup could show "Unknown error occurred" if the controller reported a zone name, or a zone appeared, between opening the zones screen and saving it. Now the save uses the zones the screen was opened with, and reopening is not needed.
- **Zone names now arrive even if the first request for them is lost** (#31). If the connection dropped just as the names were asked for, or the controller never replied, the zones kept their default names ("Group 1") until Home Assistant restarted, and the log showed an unhandled error. Now the request is repeated on a later zone status, at most every 30 seconds, until the names arrive.

## [0.6.0] - 2026-12-03

### Added
- **The integration's Configure button opens room control settings** (#22). Before, there was nowhere to set them. Now the first screen picks a room temperature sensor and a target for each zone, by zone name, and the second sets the tuning and how long a manual change wins. A zone with no sensor isn't controlled. Saving applies the settings without a restart. Room control doesn't act on them yet.

### Changed
- **The aircon's current temperature now shows in tenths of a degree** (#14). It was rounded to whole degrees, so 23.7 °C read as 24. The set-point still moves in whole degrees. The climate entity also moves to Home Assistant's `native_` temperature properties, which stop the deprecation warning on 2026.11 and keep it working in 2027.11. Home Assistant 2026.11.0 or later is now required.

### Fixed
- **The aircon gets its name and modes even when its capabilities reply is slow or lost** (#15). Before, a fresh install could name the aircon `at2plus_ac_0` and show a climate card with no modes, a lost reply left it that way until the next restart, and a restart could log "Task was destroyed but it is pending". Now setup waits briefly for the capabilities, a missing or garbled reply is asked for again, the entities update as soon as it arrives, and stopping the integration leaves no task behind.

## [0.5.2] - 2026-12-02

### Added
- A `<zone> Damper` slider per zone (0-100%, 5% steps) on the aircon device. It shows the damper setting even while the zone is off, and moving it sets the damper without turning the zone on (#11).

### Changed
- The zone control's + / - moves 5%, matching the console.

### Removed
- The read-only `<zone> Damper` sensor from 0.5.1, removed on the first start. Each slider takes its zone's area.

## [0.5.1] - 2026-12-02

### Changed
- Every zone control now sits on the aircon device, like the app's Zones screen. Entity IDs are unchanged. On the first start each zone's area is copied onto its entities and the empty per-zone devices are removed (#11).

### Added
- A read-only `<zone> Damper` % sensor per zone.

## [0.5.0] - 2026-12-01

### Changed
- Connection handling rewrite (from slippery-carrot's AirTouch 2+ Enhanced): one supervisor owns reconnects with bounded backoff, a garbled message resets the session, a failed command raises an error instead of being lost, and sockets close on reload and failed setup.
- TCP keepalive: a dead connection is noticed in about 10 seconds instead of about 16 minutes.

### Added
- TCP connection and TCP connection uptime diagnostic entities.

### Fixed
- `ImportError` for `UnitOfTemperature` on Home Assistant 2026.11 (#4).
- Console temperature read 1.2 °C low.
