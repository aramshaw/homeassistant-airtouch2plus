# Review guide

## What failure looks like here
- An entity's unique ID changes: HA creates a new entity, and Adam's automations, helpers and dashboard point at a dead one.
- The aircon or a zone does something nobody asked for: a command sent on start-up, reload or reconnect, or a different command than the one requested.
- The connection dies and doesn't come back, or entities show stale values instead of going unavailable.
- Blocking I/O in the event loop, or an unhandled exception in the read loop, which takes HA's startup or the integration down.
- A migration (registry or device clean-up) that isn't idempotent or removes something the user set (area, name).
- Private details in a public file, test, commit or PR body (see "Public repo" in CLAUDE.md). Any such finding fails the PR.

## Always check
- Unique ID formats are unchanged (list in CLAUDE.md); any new one has a migration and a test.
- A new platform is in `PLATFORMS` in `__init__.py` and has its stub in `tests/ha_stubs.py`.
- Protocol encode and decode changes have a byte-level test against a captured frame, including the CRC.
- Commands to the controller only happen in response to a user or service call; set-up and reconnect only read. One exception: room control may send zone damper commands and aircon set-point commands, and nothing else, while its Room control switch is on. Never a zone's or the aircon's power, mode or fan speed. Never on set-up, reload or reconnect before a fresh status, and never while paused. Never a damper to a zone changed by hand within the manual hold time while the integration keeps running (a reload, a restart or a start ends a hold). A start (the aircon turns on, the switch turns on, or cooling and heating change) opens the controlled zones that are on and sends the average room target; a reload, restart or reconnect is not a start. A set-point is a whole degree within the average room target plus or minus the maximum offset, at least 75 minutes after the last move or change by hand (a start, and the first easing-off move after the aircon turns on, don't wait), re-sent at most once per tick while unechoed, and given up after a few tries. One a lost connection may have swallowed is sent again after the first fresh status, unless the aircon then reports a different set-point (a change by hand, which wins). Turning the switch off sends nothing.
- Migration code runs safely twice and only fills an area or name when the user hasn't set one.

## Skip
- `custom_components/airtouch2plus/airtouch2/at2/` and `protocol/at2/` (original AirTouch 2, not 2+; not used by this fork's maintainer).

## Nit cap
5

## Evidence
Every finding names a file and line. A guess from a filename is not a finding.
