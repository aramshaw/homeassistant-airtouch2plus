"""Runs room control inside Home Assistant (#23, #24, #25).

Builds a snapshot from the client and from the room sensors' states, runs the
logic in room_control.py and keeps the results for the room control sensors.
Ticks on a timer and whenever a mapped room sensor changes.

With the Room control switch on, it sends each recommended damper change to
its zone (#24) and the supervisor's set-point to the aircon (#25). Those are
the only commands it sends: never a zone's or the aircon's power, mode or
fan speed. Nothing is sent while a pause holds, before a fresh status has
arrived since start-up or the last reconnect, or to a zone whose damper was
changed by hand within the manual hold time.

A start (#110) opens the controlled zones that are on fully and sends the
average room target as the set-point. It comes when the aircon turns on or
changes between cooling and heating with the switch on, or the switch turns on
while the aircon runs. A Home Assistant restart, a reload or a reconnect is
not a start.

Switching off sends nothing: the set-point and the dampers stay as they are.
"""
from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Callable

from airtouch2.protocol.at2plus.enums import AcMode

from homeassistant.core import callback
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_interval,
)

from .room_control import (
    DAMPER_STEP,
    Aircon,
    Mode,
    Reason,
    SetpointRecommendation,
    SetpointState,
    Settings,
    Snapshot,
    Zone,
    ZoneState,
    _aircon_pause,
    average_target,
    sensor_stale,
    setpoint_limits,
    supervise,
    tick,
)

_LOGGER = logging.getLogger(__name__)

TICK_INTERVAL = timedelta(seconds=60)

OFF = "off"
ADVISORY = "advisory"
ACTIVE = "active"
PAUSED = "paused"

# A set-point the aircon hasn't echoed is sent again once this long has
# passed, and given up after this many sends until the set-point wanted
# changes. The aircon occasionally ignores a control frame (#25).
SETPOINT_RESEND_AFTER = 60.0  # seconds
SETPOINT_TRIES = 3

# A send no status has shown after this long didn't take: an echo comes within
# seconds, and the client polls the aircon every 4 minutes.
ECHO_LIMIT = 300.0  # seconds

# Reasons that mean the zone isn't being controlled at the moment.
PAUSE_REASONS = frozenset({
    Reason.AIRCON_OFF, Reason.DISCONNECTED, Reason.MODE_NOT_SERVED,
    Reason.ZONE_OFF, Reason.SENSOR_STALE, Reason.MANUAL_HOLD,
})

# Everything else (auto before it picks a side, dry, fan) is not served.
_MODES = {AcMode.COOL: Mode.COOL, AcMode.AUTO_COOL: Mode.COOL,
          AcMode.HEAT: Mode.HEAT, AcMode.AUTO_HEAT: Mode.HEAT}


def _damper_to_send(damper: int) -> int:
    """The damper as room control sends it: a multiple of the controller's
    step, and never below one step. The options screen allows a zone minimum
    of 0, and a 0% damper may close the zone: room control never turns a
    zone off."""
    return max(DAMPER_STEP, DAMPER_STEP * round(damper / DAMPER_STEP))


def _valid_damper(value) -> bool:
    return type(value) is int and 0 <= value <= 100


@dataclass(frozen=True)
class ZoneAdvice:
    """`suggested` is the recommended damper as room control would send it,
    or the current one when that is no change (`change` False). `controlling` is True while
    room control drives the dampers."""

    zone_id: int
    current: int
    suggested: int
    change: bool
    reason: Reason
    controlling: bool = False

    @property
    def status(self) -> str:
        if self.reason in PAUSE_REASONS:
            return PAUSED
        return ACTIVE if self.controlling else ADVISORY


@dataclass(frozen=True)
class SetpointAdvice:
    current: int
    suggested: int
    change: bool
    reason: Reason


class RoomControlRunner:
    """Owns room control's state for one config entry."""

    def __init__(self, hass, client, settings: Settings, clock: Callable[[], float] = time.time) -> None:
        self.hass = hass
        self.client = client
        self.settings = settings
        self.ac_id = next(iter(client.aircons_by_id))
        self._clock = clock
        self.enabled = False
        self.average: int | None = None  # the average room target, whole degrees (#110)
        self.zones: dict[int, ZoneAdvice] = {}
        # Each controlled zone's room temperature minus its target, in °C to
        # 0.1 (#86). A zone whose room sensor can't be used isn't in it.
        self.off_target: dict[int, float] = {}
        self.setpoint: SetpointAdvice | None = None
        self.status = OFF
        self.reason: Reason | None = None
        self._zone_state: dict[int, ZoneState] = {}
        self._setpoint_state = SetpointState()
        self._last_setpoint: int | None = None
        self._unsubscribe: list[Callable[[], None]] = []
        self._listeners: list[Callable[[], None]] = []
        self._seen: dict[int, int] = {}  # each controlled zone's damper at the last tick
        # The damper last sent to a zone, until a fresh status settles it (#71),
        # and the zone's status in hand when that send went out.
        self._sent: dict[int, int] = {}
        self._sent_over: dict[int, object] = {}
        self._hold_until: dict[int, float] = {}  # manual hold, by zone id
        self._send_failing = False
        # Set-point control (#25). `_desired` is the set-point room control
        # is driving, kept until the aircon echoes it: the supervisor works
        # from it meanwhile, not from the set-point the aircon still reports.
        self._desired: int | None = None
        self._desired_reason: Reason | None = None
        self._tries = 0  # sends of `_desired`
        self._last_send: float | None = None
        self._gave_up = False
        self._start_due = False  # a start waits for a fresh status and a usable room (#110)
        self._turned_on = False  # the start due is for an aircon that turned on, not one already running
        # The side the aircon last ran on, `Mode.OTHER` once it is seen off,
        # None until it is known: what makes the next status a start.
        self._side: Mode | None = None
        # A former spill zone the floor left open, after a restart or reload
        # that changed the spill zone setting (#93): zone id -> (its own
        # damper, the dampers the floor left it at).
        self._spill_returns: dict[int, tuple[int, set[int]]] = {}
        self._setpoint_failing = False
        # The library replaces a status object with each status it receives,
        # so a status that is not one of these has arrived since. The aircon
        # status setup waited for doesn't count: the first command waits for
        # the next one (the client asks for one at least every 4 minutes).
        # Zone statuses only arrive on a change, so setup's count at start-up.
        self._ac_status_before = client.aircons_by_id[self.ac_id].status
        self._group_statuses_before: dict[int, object] = {}

    def start(self) -> None:
        """Tick on the timer and when a mapped room sensor changes. Watch the
        connection: after a reconnect, commands wait for fresh statuses."""
        self._unsubscribe.append(
            async_track_time_interval(self.hass, self._on_timer, TICK_INTERVAL))
        sensors = [zone.sensor for zone in self.settings.controlled_zones.values()]
        if sensors:
            self._unsubscribe.append(
                async_track_state_change_event(self.hass, sensors, self._on_sensor))
        self._unsubscribe.append(self.client.add_connection_callback(self._on_connection))

    def stop(self) -> None:
        while self._unsubscribe:
            self._unsubscribe.pop()()

    def add_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(listener)

        def remove() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return remove

    def update_settings(self, settings: Settings) -> None:
        """New zone targets, without a reload (#54). The watched sensors are
        unchanged: a sensor change reloads the entry instead."""
        self.settings = settings
        self.tick()

    def set_enabled(self, enabled: bool, *, start: bool = True) -> None:
        """Switching on is a start (#110), unless the switch is only being
        restored after a restart or reload (`start` False). Switching off
        ends any manual hold and sends nothing."""
        if enabled and not self.enabled:
            self._turned_on = False  # with the switch off, it was running already
            if start:
                self._start_due = True
        self.enabled = enabled
        if not enabled:
            self._start_due = False
            self._hold_until.clear()
        self.tick()

    def restore_last_move(self, moved) -> None:
        """When the set-point last moved, saved before a restart or reload, so
        the wait after it carries on. Bad or missing data is ignored."""
        if type(moved) in (int, float) and math.isfinite(moved) and moved <= self._clock():
            self._setpoint_state = SetpointState(last_move=moved)

    def restore_setpoints(self, setpoints) -> None:
        """The set-points saved before a restart or reload (see
        `known_setpoints`). If the aircon reports any other, it was changed by
        hand meanwhile, which starts the wait. Bad or missing data is ignored."""
        if not isinstance(setpoints, list) or not setpoints or any(type(value) is not int for value in setpoints):
            return
        current = self._current_setpoint()
        if current is not None and current not in setpoints:
            self._setpoint_state = SetpointState(last_move=self._clock())

    @property
    def known_setpoints(self) -> list[int]:
        """The set-point the aircon last reported, and one room control sent
        that it hasn't shown yet."""
        return [value for value in (self._last_setpoint, self._desired) if value is not None]

    @property
    def last_move(self) -> float | None:
        """When the set-point last moved, by room control or by hand."""
        return self._setpoint_state.last_move

    def restore_spill(self, saved) -> None:
        """The own dampers saved before a restart or reload (see
        `spill_dampers`). A zone that reports a damper the floor didn't leave
        it at was changed meanwhile and keeps it; so does a zone room control
        now controls. The spill zone gets its own damper back once the floor
        no longer needs it; a former spill zone goes back to it (see
        `_return_former_spill_zones`). Bad or missing data is ignored."""
        groups = self.client.groups_by_id
        for record in saved if isinstance(saved, list) else ():
            if not isinstance(record, dict):
                continue
            zone_id, own, opening = record.get("zone"), record.get("own"), record.get("open")
            if not (type(zone_id) is int and _valid_damper(own) and isinstance(opening, list)
                    and all(_valid_damper(damper) for damper in opening)):
                continue
            group = groups.get(zone_id)
            if group is None or zone_id in self.settings.controlled_zones or group.status.damp not in opening:
                continue
            if zone_id == self.settings.spill_zone:
                self._zone_state[zone_id] = ZoneState(spill_base=own)
            else:
                self._spill_returns[zone_id] = (own, set(opening))

    @property
    def spill_dampers(self) -> list[dict[str, object]]:
        """Each zone the airflow floor holds open past its own damper (#93):
        the spill zone, and any former spill zone still to go back. Saved
        with the switch, so a restart or reload doesn't lose them. `open` is
        the damper the zone reports and any sent to it still in flight.
        Reading it changes nothing."""
        owed = {zone_id: own for zone_id, (own, _) in self._spill_returns.items()}
        spill = self.settings.spill_zone
        state = self._zone_state.get(spill)
        if state is not None and state.spill_base is not None and spill not in self.settings.controlled_zones:
            owed[spill] = state.spill_base
        groups = self.client.groups_by_id
        return [
            {"zone": zone_id, "own": own, "open": sorted(
                {groups[zone_id].status.damp} | ({self._sent[zone_id]} if zone_id in self._sent else set()))}
            for zone_id, own in sorted(owed.items()) if zone_id in groups
        ]

    @callback
    def _on_timer(self, _now) -> None:
        self.tick()

    @callback
    def _on_sensor(self, _event) -> None:
        self.tick()

    @callback
    def _on_connection(self) -> None:
        """Connected or disconnected: the statuses held now are old. A
        set-point still on its way may be lost with the connection, so it is
        kept, to go again once a fresh status shows it is needed. One the
        aircon ignored while the connection was up is not."""
        if self._gave_up and self._clock() - self._last_send > ECHO_LIMIT:
            self._drop_desire()
        self._tries, self._last_send, self._gave_up = 0, None, False
        self._ac_status_before = self.client.aircons_by_id[self.ac_id].status
        self._group_statuses_before = {
            zone_id: group.status for zone_id, group in self.client.groups_by_id.items()
        }

    def _has_fresh_status(self) -> bool:
        """An aircon status and the zones' statuses have arrived since
        start-up or the last (re)connect. A lost connection is a pause of
        its own (`_aircon_pause`)."""
        if self.client.aircons_by_id[self.ac_id].status is self._ac_status_before:
            return False
        groups = self.client.groups_by_id
        return all(
            groups[zone_id].status is not before
            for zone_id, before in self._group_statuses_before.items()
            if zone_id in groups
        )

    @callback
    def tick(self) -> None:
        """One control step. Computes advice whether the switch is on or off,
        and with it on, sends the damper changes and the set-point."""
        aircon = self.client.aircons_by_id[self.ac_id]
        now = self._clock()
        self._watch_side(aircon)
        rooms = self._controlled_rooms(now)
        held = self._held_zones(now)
        snapshot = self._snapshot(aircon, now, rooms, held)
        self.average = average_target(snapshot.aircon.mode, rooms, now, self.settings.config)
        controlling = (
            self.enabled and _aircon_pause(snapshot.aircon) is None and self._has_fresh_status()
        )
        starting = controlling and self._start_due and self.average is not None
        if starting:
            # A start ends any manual hold.
            self._start_due = False
            self._hold_until.clear()
            held = set()
            snapshot = self._snapshot(aircon, now, rooms, held)

        previous = self._zone_state
        recommendations, zone_state = tick(snapshot, previous, self.settings.config, start=starting)
        # An uncontrolled spill zone the floor can't use now (off, or held)
        # keeps its own damper for when it can (#93).
        spill_id = self.settings.spill_zone
        if spill_id in previous and spill_id not in zone_state and spill_id not in self.settings.controlled_zones:
            zone_state[spill_id] = previous[spill_id]
        zones = {zone.zone_id: zone for zone in snapshot.zones}
        sent: set[int] = set()
        self.zones = {}
        for zone_id in self.settings.controlled_zones:
            if zone_id in held:
                damper = self.client.groups_by_id[zone_id].status.damp
                self.zones[zone_id] = ZoneAdvice(
                    zone_id, damper, damper, False, Reason.MANUAL_HOLD, controlling)
                continue
            zone = zones.get(zone_id)
            if zone is None:
                continue
            rec = recommendations[zone_id]
            # The suggestion is the damper that would be sent, switch on or
            # off. No change (damper None, or one that rounds to the current
            # damper) shows the current damper: the airflow floor can give a
            # reason without a change.
            suggested = zone.damper if rec.damper is None else _damper_to_send(rec.damper)
            change = suggested != zone.damper
            if controlling and change and self._send_damper(zone, suggested):
                sent.add(zone_id)
            self.zones[zone_id] = ZoneAdvice(
                zone_id, zone.damper, suggested, change, rec.reason, controlling)
        # A spill zone that isn't controlled gets only the floor's opening (#93).
        spill = recommendations.get(snapshot.spill_zone)
        if controlling and spill is not None and snapshot.spill_damper is not None:
            self._send_zone_damper(spill.zone_id, snapshot.spill_damper, spill.damper)
        self._return_former_spill_zones(controlling)

        # Only a damper actually sent starts the rate limit: a suggestion that
        # wasn't sent must not hold back the next one.
        self._zone_state = {
            zone_id: state if zone_id in sent
            else replace(state, last_change=previous.get(zone_id, ZoneState()).last_change)
            for zone_id, state in zone_state.items()
        }
        self.setpoint = self._supervise(snapshot, controlling, starting)
        self.status, self.reason = self._status(snapshot)
        self.off_target = self._off_target(now)
        for listener in list(self._listeners):
            listener()

    def _watch_side(self, aircon) -> None:
        """Turning on, or changing between cooling and heating, makes a start
        due (#110). The first side seen doesn't: Home Assistant restarted while
        the aircon ran. Passing through a mode room control doesn't serve and
        back to the same side doesn't either."""
        mode = _MODES.get(aircon.status.mode, Mode.OTHER)
        if not aircon.is_on():
            self._side = Mode.OTHER
        elif mode is not Mode.OTHER:
            before, self._side = self._side, mode
            if before not in (None, mode):
                self._start_due = True
            if before is Mode.OTHER:
                self._turned_on = True

    def _off_target(self, now: float) -> dict[int, float]:
        """Room minus target for each controlled zone, in any mode, whatever
        room control is doing: only a room sensor it can't use leaves a zone
        out. `+ 0.0` shows a reading just under the target as 0.0, not -0.0."""
        off_target = {}
        for zone_id, zone in self.settings.controlled_zones.items():
            temperature, reported_at = self._room(zone.sensor)
            if not sensor_stale(temperature, reported_at, now, self.settings.config):
                off_target[zone_id] = round(temperature - zone.target, 1) + 0.0
        return off_target

    def _watched_zones(self) -> set[int]:
        """The zones whose dampers room control may send: the controlled
        zones, the spill zone and any former spill zone still to go back
        (#93). Watching one applies #71's rule to its sends: a send a fresh
        status doesn't show didn't take, and goes again."""
        watched = set(self.settings.controlled_zones) | set(self._spill_returns)
        if self.settings.spill_zone is not None:
            watched.add(self.settings.spill_zone)
        return watched

    def _return_former_spill_zones(self, controlling: bool) -> None:
        """A former spill zone the floor left open goes back to its own
        damper (#93) while room control is controlling and the zone is on,
        as the spill zone does. At any damper but the floor's opening it is
        back, or was changed by hand and keeps that damper: either way it is
        done with, and nothing more is sent to it."""
        groups = self.client.groups_by_id
        for zone_id, (own, opening) in list(self._spill_returns.items()):
            group = groups[zone_id]
            damper = group.status.damp
            if damper not in opening:
                del self._spill_returns[zone_id]
            elif controlling and group.is_on():
                self._send_zone_damper(zone_id, damper, own)

    def _held_zones(self, now: float) -> set[int]:
        """Watch each controlled zone's damper, and the spill zone's. A
        change the runner didn't send came from the console or the app: while
        the switch is on, the zone is held for the manual hold time. Returns
        the zones held now. An uncontrolled spill zone changed by hand keeps
        its new damper as its own, switch on or off (#93).

        A zone status that arrived after a send and doesn't show it means the
        send didn't take (#71): its record goes, so a later change to that
        damper is a manual one."""
        groups = self.client.groups_by_id
        watched = self._watched_zones()
        for zone_id in watched:
            group = groups.get(zone_id)
            if group is None:
                continue
            damper = group.status.damp
            seen = self._seen.get(zone_id)
            self._seen[zone_id] = damper
            sent_over = self._sent_over.get(zone_id)
            if sent_over is not None and group.status is not sent_over and damper != self._sent.get(zone_id):
                self._forget_send(zone_id)
            if seen is None or damper == seen:
                continue
            if damper == self._forget_send(zone_id):
                continue  # the controller echoing the runner's own change
            if zone_id not in self.settings.controlled_zones:
                self._zone_state.pop(zone_id, None)  # the spill zone's own damper is now this one
            if self.enabled:
                self._hold_until[zone_id] = now + self.settings.manual_hold
        self._hold_until = {z: until for z, until in self._hold_until.items() if until > now}
        return {z for z in self._hold_until if z in groups and z in watched}

    def _forget_send(self, zone_id: int) -> int | None:
        """Drop a zone's send record. Returns the damper it held."""
        self._sent_over.pop(zone_id, None)
        return self._sent.pop(zone_id, None)

    def _send_damper(self, zone: Zone, damper: int) -> bool:
        return self._send_zone_damper(zone.zone_id, zone.damper, damper)

    def _send_zone_damper(self, zone_id: int, current: int, damper: int) -> bool:
        """Send one zone's new damper, as `_damper_to_send` gives it. Only
        the damper: the zone's power is left as it is. Returns whether
        anything was sent. A value already sent and not yet echoed is still
        in flight, so it isn't sent again (a failed send drops its record)."""
        value = _damper_to_send(damper)
        if value == current or self._sent.get(zone_id) == value:
            return False
        group = self.client.groups_by_id[zone_id]
        self._forget_send(zone_id)
        self._sent[zone_id] = value
        self.hass.async_create_task(
            self._async_set_damp(zone_id, group, value),
            f"AirTouch room control zone {zone_id} damper")
        return True

    async def _async_set_damp(self, zone_id: int, group, value: int) -> None:
        """A failed send is logged once until a send succeeds, and not
        retried here: the rate limit lets a later tick try again. A failed
        send usually doesn't reach the controller, so its record goes and a
        change to that value is a manual change. If it did reach it, its echo
        starts a hold: the fail-safe outcome. The record goes only if it still
        holds this send's value: a newer send to the zone keeps its own.

        The zone's status in hand as the send goes out is kept with the
        record: a status after it is one that could show the send (#71)."""
        if self._sent.get(zone_id) == value:
            self._sent_over[zone_id] = group.status
        try:
            await group.set_damp(value)
        except Exception as err:
            if self._sent.get(zone_id) == value:
                self._forget_send(zone_id)
            if self._send_failing:
                _LOGGER.debug("Room control could not set a zone damper: %s", err)
            else:
                self._send_failing = True
                _LOGGER.warning(
                    "Room control could not set a zone damper (%s); it tries again later", err)
            return
        self._send_failing = False
        _LOGGER.debug("Room control set zone %s damper to %s%%", group.status.id, value)

    def _current_setpoint(self) -> int | None:
        set_point = self.client.aircons_by_id[self.ac_id].status.set_point
        return None if set_point is None else int(round(set_point))

    def _supervise(self, snapshot: Snapshot, controlling: bool, starting: bool) -> SetpointAdvice | None:
        current = self._current_setpoint()
        if current is None:
            return None
        now = snapshot.now
        changed = self._last_setpoint is not None and current != self._last_setpoint
        self._last_setpoint = current
        if current == self._desired:
            self._drop_desire()  # echoed: done
        elif changed:
            # Changed by hand: it is the new current value, and room control
            # carries on from it after the usual wait.
            self._drop_desire()
            self._setpoint_state = replace(self._setpoint_state, last_move=now)
        if starting:
            # An aircon that just turned on has no old set-point for the rooms
            # to be feeling still. One already running does, so a start that
            # changes it counts as a move.
            last_move = None if self._turned_on else now if current != self.average else self.last_move
            self._setpoint_state = SetpointState(last_move=last_move)
            self._turned_on = False
        elif controlling and self._desired is not None and self._last_send is None and self.last_move is not None:
            # Kept through a lost connection: the aircon gets the move only
            # now, so the wait after it starts now.
            self._setpoint_state = replace(self._setpoint_state, last_move=now)

        # A set-point sent and not yet echoed is the one to work from.
        working = current if self._desired is None or self._gave_up else self._desired
        rec, self._setpoint_state = supervise(
            snapshot, working, self.average, self._setpoint_state, self.settings.config)
        if rec.reason is Reason.EASING_OFF and any(self._opening(zone, now) for zone in snapshot.zones):
            rec = SetpointRecommendation(None, Reason.HOLDING)
        if starting:
            rec = SetpointRecommendation(self.average, Reason.STARTED)

        if not controlling:
            if not self.enabled or _aircon_pause(snapshot.aircon) not in (None, Reason.DISCONNECTED):
                self._drop_desire()  # not for a lost connection, or the wait for a fresh status after it
            suggested = current if rec.setpoint is None else rec.setpoint
            return SetpointAdvice(current, suggested, rec.setpoint is not None, rec.reason)

        if rec.setpoint is not None:
            self._drop_desire()
            if not starting:
                self._setpoint_state = replace(self._setpoint_state, last_move=now)
            if rec.setpoint != current:
                self._desired, self._desired_reason = rec.setpoint, rec.reason
        elif self._desired is not None and not self._within_limits(self._desired):
            self._drop_desire()  # the targets changed, or no room is left
        if self._desired is None:
            return SetpointAdvice(current, current, False, rec.reason)
        self._send_setpoint(now)
        return SetpointAdvice(current, self._desired, True, self._desired_reason)

    def _opening(self, zone: Zone, now: float) -> bool:
        """A damper sent further open and not yet echoed isn't at its minimum:
        right after a start, the zones report the old ones."""
        last_change = self._zone_state[zone.zone_id].last_change
        return (self._sent.get(zone.zone_id, 0) > zone.damper
                and last_change is not None and now - last_change < ECHO_LIMIT)

    def _within_limits(self, setpoint: int) -> bool:
        if self.average is None:
            return False
        lower, upper = setpoint_limits(self.average, self.settings.config)
        return lower <= setpoint <= upper

    def _drop_desire(self) -> None:
        self._desired = self._desired_reason = None
        self._tries = 0
        self._last_send = None
        self._gave_up = False

    def _send_setpoint(self, now: float) -> None:
        """Send the set-point wanted, in whole degrees. At most once per
        tick, again after `SETPOINT_RESEND_AFTER` while the aircon doesn't
        echo it, and not after `SETPOINT_TRIES` sends until it changes."""
        if self._gave_up:
            return
        if self._last_send is not None and now - self._last_send < SETPOINT_RESEND_AFTER:
            return
        value = self._desired
        if self._tries >= SETPOINT_TRIES:
            self._gave_up = True
            _LOGGER.warning(
                "The aircon did not take room control's set-point of %s °C after %s tries; "
                "room control stops sending it until the set-point it wants changes",
                value, self._tries)
            return
        self._tries += 1
        self._last_send = now
        self.hass.async_create_task(
            self._async_set_setpoint(value), "AirTouch room control set-point")

    async def _async_set_setpoint(self, value: int) -> None:
        """Only the set-point: the aircon's power, mode and fan speed are
        left as they are. A failed send is logged once until a send
        succeeds; the resend on a later tick is the retry."""
        try:
            await self.client.aircons_by_id[self.ac_id].set_setpoint(value)
        except Exception as err:
            if self._setpoint_failing:
                _LOGGER.debug("Room control could not set the set-point: %s", err)
            else:
                self._setpoint_failing = True
                _LOGGER.warning(
                    "Room control could not set the set-point (%s); it tries again later", err)
            return
        self._setpoint_failing = False
        _LOGGER.debug("Room control set the set-point to %s °C", value)

    def _status(self, snapshot: Snapshot) -> tuple[str, Reason | None]:
        if not self.enabled:
            return OFF, None
        aircon_pause = _aircon_pause(snapshot.aircon)
        if aircon_pause is not None:
            return PAUSED, aircon_pause
        reasons = {advice.reason for advice in self.zones.values()}
        if all(advice.status == PAUSED for advice in self.zones.values()):
            return PAUSED, next(iter(reasons)) if len(reasons) == 1 else Reason.NO_ROOMS
        if not self._has_fresh_status():
            return PAUSED, Reason.WAITING_FOR_STATUS
        return ACTIVE, None

    def _controlled_rooms(self, now: float) -> tuple[Zone, ...]:
        """Every controlled zone, held or not, with its room's reading."""
        rooms = []
        for zone_id, zone in self.settings.controlled_zones.items():
            group = self.client.groups_by_id.get(zone_id)
            if group is not None:
                temperature, reported_at = self._room(zone.sensor)
                rooms.append(Zone(
                    zone_id=zone_id, on=group.is_on(), damper=group.status.damp,
                    temperature=temperature, reported_at=reported_at, target=zone.target,
                ))
        return tuple(rooms)

    def _snapshot(self, aircon, now: float, rooms: tuple[Zone, ...], held: set[int]) -> Snapshot:
        """A held zone is left out of control, and its damper counts towards
        the airflow floor like an uncontrolled zone's. So does a spill zone
        that is held, and one that is off doesn't count: the floor then works
        as it would without one (#93)."""
        groups = self.client.groups_by_id
        controlled = self.settings.controlled_zones
        spill = self.settings.spill_zone
        spill_group = groups.get(spill)
        if spill_group is None or spill in held or not spill_group.is_on():
            spill = None
        spill_damper = spill_group.status.damp if spill is not None and spill not in controlled else None
        others = tuple(
            group.status.damp for zone_id, group in groups.items()
            if (zone_id not in controlled or zone_id in held) and group.is_on()
            and not (zone_id == spill and spill_damper is not None)
        )
        mode = _MODES.get(aircon.status.mode, Mode.OTHER)
        return Snapshot(
            now=now,
            aircon=Aircon(on=aircon.is_on(), connected=self.client.connected, mode=mode),
            zones=tuple(room for room in rooms if room.zone_id not in held),
            other_dampers=others,
            spill_zone=spill,
            spill_damper=spill_damper,
        )

    def _room(self, entity_id: str) -> tuple[float | None, float | None]:
        """The room temperature and when it was last reported. A sensor that is
        missing, unavailable or not a number gives (None, None): stale."""
        state = self.hass.states.get(entity_id)
        if state is None:
            return None, None
        try:
            temperature = float(state.state)
        except (TypeError, ValueError):
            return None, None
        if not math.isfinite(temperature):
            return None, None
        # last_reported moves on every report, even when the value is unchanged.
        reported = getattr(state, "last_reported", None) or state.last_updated
        return temperature, reported.timestamp()
