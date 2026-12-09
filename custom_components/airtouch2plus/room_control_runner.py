"""Runs room control inside Home Assistant (#23, #24, #25).

Builds a snapshot from the client and from the room sensors' states, runs the
logic in room_control.py and keeps the results for the room control sensors.
Ticks on a timer and whenever a mapped room sensor changes.

With the Room control switch on, it sends each recommended damper change to
its zone (#24) and the supervisor's set-point to the aircon (#25). Those are
the only commands it sends: never a zone's or the aircon's power, mode or
fan speed. Nothing is sent while a pause holds, before a fresh status has
arrived since start-up or the last reconnect, to a zone whose damper was
changed by hand within the manual hold time, or a set-point within the
manual hold time of a set-point change made by hand.

Switching off sends one command: the set-point back to the baseline, if room
control had moved it or a set-point it sent lands afterwards. After that,
nothing is sent while the switch is off.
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
    SETPOINT_MAX,
    SETPOINT_MIN,
    Aircon,
    Mode,
    Reason,
    SetpointState,
    Settings,
    Snapshot,
    Zone,
    ZoneState,
    _aircon_pause,
    sensor_stale,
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
# A set-point sent counts as room control's own when the aircon reports it
# within this long of its last send: longer than the 4 minutes within which
# the client asks for a status. After that, a change to it is a manual one.
# The wait runs only while connected with a fresh status: after a reconnect
# it starts again from the first fresh status.
SETPOINT_ECHO_WAIT = 300.0  # seconds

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


def _valid_setpoint(value) -> bool:
    return type(value) is int and SETPOINT_MIN <= value <= SETPOINT_MAX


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
        self.baseline: int | None = None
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
        # Each set-point sent and not failed, with when it was last sent,
        # until it is echoed or `SETPOINT_ECHO_WAIT` passes.
        self._setpoint_sent: dict[int, float] = {}
        self._echo_wait_paused = False  # the connection dropped since the wait last ran
        self._setpoint_hold_until: float | None = None  # manual hold of the set-point
        self._restore_to: int | None = None  # the baseline to send back after switching off
        # (baseline, set-points that keep it) saved before a restart
        self._restored: tuple[int, set[int]] | None = None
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

    def set_enabled(self, enabled: bool) -> None:
        """Switching on keeps the aircon's set-point as the baseline: while
        off, the baseline follows the set-point (see `_supervise`). Switching
        off ends any manual hold, and sends the baseline back once if room
        control had moved the set-point or a set-point it sent may still
        land (see `_send_restore`). Restoring the switch on at start-up sends
        nothing until a fresh status arrives (see `_has_fresh_status`)."""
        if self.enabled and not enabled:
            current = self._current_setpoint()
            if self.baseline is not None and current is not None and (
                    current != self.baseline or self._unechoed(self._clock())):
                self._restore_to = self.baseline
        elif enabled and not self.enabled:
            if self._restore_to is not None:
                # Back on before the baseline went out: it is still the baseline.
                self.baseline, self._restore_to = self._restore_to, None
        self.enabled = enabled
        if not enabled:
            self._hold_until.clear()
            self._setpoint_hold_until = None
            self._drop_desire()
        self.tick()

    def restore(self, baseline, setpoint, sent=None) -> None:
        """The baseline, the aircon's set-point and the set-point room
        control sent and hadn't seen echoed, saved before a restart (see the
        switch). If the aircon reports either set-point, the saved baseline
        stays the baseline: the set-point may be room control's own move,
        landing while Home Assistant was down. Otherwise someone changed it
        meanwhile, and it becomes the baseline."""
        if all(_valid_setpoint(v) for v in (baseline, setpoint)):
            reported = {setpoint, sent} if _valid_setpoint(sent) else {setpoint}
            self._restored = (baseline, reported)

    def restore_pending(self, restore_to, setpoint, sent=None) -> None:
        """With the switch restored to off: the baseline still waiting to go
        back when Home Assistant stopped (see `_send_restore`). It waits
        again, unless the aircon reports neither the saved set-point nor the
        one room control sent: then someone changed it meanwhile, and
        nothing goes back."""
        if all(_valid_setpoint(v) for v in (restore_to, setpoint)):
            reported = {setpoint, sent} if _valid_setpoint(sent) else {setpoint}
            if self._current_setpoint() in reported:
                self._restore_to = restore_to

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

    @property
    def pending_restore(self) -> int | None:
        """The baseline waiting to go back after switching off."""
        return self._restore_to

    @property
    def last_setpoint(self) -> int | None:
        """The aircon's set-point at the last tick."""
        return self._last_setpoint

    @property
    def sent_setpoint(self) -> int | None:
        """The set-point room control sent last, while it may still land.
        Reading it changes nothing: Home Assistant reads it between ticks."""
        unechoed, _ = self._echo_records(self._clock())
        return max(unechoed, key=unechoed.get) if unechoed else None

    @callback
    def _on_timer(self, _now) -> None:
        self.tick()

    @callback
    def _on_sensor(self, _event) -> None:
        self.tick()

    @callback
    def _on_connection(self) -> None:
        """Connected or disconnected: the statuses held now are old, and the
        echo wait pauses until a fresh one arrives (see `_unechoed`)."""
        self._ac_status_before = self.client.aircons_by_id[self.ac_id].status
        self._group_statuses_before = {
            zone_id: group.status for zone_id, group in self.client.groups_by_id.items()
        }
        self._echo_wait_paused = True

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
        held = self._held_zones(now)
        snapshot = self._snapshot(aircon, now, held)
        controlling = (
            self.enabled and _aircon_pause(snapshot.aircon) is None and self._has_fresh_status()
        )

        previous = self._zone_state
        recommendations, zone_state = tick(snapshot, previous, self.settings.config)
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
        self.setpoint = self._supervise(snapshot, controlling)
        self.status, self.reason = self._status(snapshot)
        self.off_target = self._off_target(now)
        for listener in list(self._listeners):
            listener()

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

    def _supervise(self, snapshot: Snapshot, controlling: bool) -> SetpointAdvice | None:
        current = self._current_setpoint()
        if current is None:
            return None
        now = snapshot.now
        changed = self._last_setpoint is not None and current != self._last_setpoint
        # The aircon echoing a set-point room control sent: late, or after a
        # resend, it is still room control's own change.
        own = current in self._unechoed(now)
        # Advisory: the suggestion applied by hand.
        applied = (
            changed and not own and self._desired is None and self.setpoint is not None
            and self.setpoint.change and current == self.setpoint.suggested
        )
        if not self.enabled:
            self.baseline = current
            if changed and not own:
                self._restore_to = None  # changed by hand since switching off: it stays
        elif self.baseline is None:
            self.baseline = self._baseline_at_start(current)
        elif changed and not own and not applied:
            # Changed, and not by room control: a manual change. It becomes
            # the baseline and wins for the manual hold time.
            self.baseline = current
            self._setpoint_hold_until = now + self.settings.manual_hold
            self._setpoint_sent.clear()
            self._drop_desire()
        if own and current == self._desired:
            self._setpoint_sent.clear()
            self._drop_desire()  # echoed: done
        if applied:
            # The suggestion was applied: restart the timers, as a move does.
            self._setpoint_state = SetpointState()
        self._last_setpoint = current

        if self._setpoint_hold_until is not None and now >= self._setpoint_hold_until:
            self._setpoint_hold_until = None
        if self._setpoint_hold_until is not None:
            self._setpoint_state = SetpointState()
            return SetpointAdvice(current, current, False, Reason.MANUAL_HOLD)

        if not controlling:
            self._drop_desire()
            if not self.enabled:
                self._send_restore(current, now)
            # Nothing is applied here, so a suggested move must not restart
            # the timers: the suggestion stays until it is applied or no
            # longer holds, and other rooms' timers keep running meanwhile.
            rec, self._setpoint_state = supervise(
                snapshot, current, self.baseline, self._setpoint_state, self.settings.config,
                restart_timers=False)
            suggested = current if rec.setpoint is None else rec.setpoint
            return SetpointAdvice(current, suggested, rec.setpoint is not None, rec.reason)

        # Driving the set-point: until the aircon echoes it, the supervisor
        # works from the set-point sent, not from the one still reported.
        # Once given up, the next move is one step from the one reported.
        working = current if self._desired is None or self._gave_up else self._desired
        rec, self._setpoint_state = supervise(
            snapshot, working, self.baseline, self._setpoint_state, self.settings.config)
        if rec.reason is Reason.NO_ROOMS:
            self._drop_desire()
        elif rec.setpoint is not None:
            self._drop_desire()
            if rec.setpoint != current:
                self._desired, self._desired_reason = rec.setpoint, rec.reason
        if self._desired is None:
            return SetpointAdvice(current, current, False, rec.reason)
        self._send_setpoint(now)
        reason = rec.reason if rec.setpoint is not None else self._desired_reason
        return SetpointAdvice(current, self._desired, True, reason)

    def _baseline_at_start(self, current: int) -> int:
        restored, self._restored = self._restored, None
        if restored is not None and current in restored[1]:
            return restored[0]
        return current

    def _unechoed(self, now: float) -> dict[int, float]:
        """The set-points sent that may still land: a record goes
        `SETPOINT_ECHO_WAIT` after its last send, so after a pause a change
        to that value is a manual one. The wait doesn't run while the
        connection is down or a fresh status hasn't arrived since: a send
        that landed before the link dropped shows on the first fresh status
        after it, so the wait starts again from then."""
        records, waiting = self._echo_records(now)
        if waiting:
            self._setpoint_sent, self._echo_wait_paused = records, False
        return self._setpoint_sent

    def _echo_records(self, now: float) -> tuple[dict[int, float], bool]:
        """The records as `_unechoed` leaves them at `now`, and whether the
        wait runs, without changing anything."""
        if not self.client.connected or not self._has_fresh_status():
            return self._setpoint_sent, False
        records = (
            dict.fromkeys(self._setpoint_sent, now) if self._echo_wait_paused
            else self._setpoint_sent
        )
        return {
            value: sent for value, sent in records.items() if now - sent < SETPOINT_ECHO_WAIT
        }, True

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
        self._setpoint_sent[value] = now
        self.hass.async_create_task(
            self._async_set_setpoint(value), "AirTouch room control set-point")

    def _send_restore(self, current: int, now: float) -> None:
        """After switching off, send the baseline once: with the connection
        up and a fresh status since start-up or the last reconnect, whether
        the aircon is on or off (the command leaves its power and mode as
        they are). Dropped if the set-point is changed by hand first. While
        the aircon still reports the baseline and a set-point room control
        sent may still land, it waits: if that one lands, the baseline goes
        back after it."""
        if self._restore_to is None or not self.client.connected or not self._has_fresh_status():
            return
        if self._restore_to == current and self._unechoed(now):
            return
        value, self._restore_to = self._restore_to, None
        if value != current:
            self.hass.async_create_task(
                self._async_set_setpoint(value, restore=True), "AirTouch room control set-point")

    async def _async_set_setpoint(self, value: int, restore: bool = False) -> None:
        """Only the set-point: the aircon's power, mode and fan speed are
        left as they are. A failed send is logged once until a send
        succeeds; it drops its record, so a change to that value counts as
        a manual change. A failed restore is tried again on a later tick."""
        try:
            await self.client.aircons_by_id[self.ac_id].set_setpoint(value)
        except Exception as err:
            self._setpoint_sent.pop(value, None)
            if restore and not self.enabled and self._restore_to is None:
                self._restore_to = value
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

    def _snapshot(self, aircon, now: float, held: set[int]) -> Snapshot:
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
        zones = []
        for zone_id, zone in controlled.items():
            group = groups.get(zone_id)
            if group is None or zone_id in held:
                continue
            temperature, reported_at = self._room(zone.sensor)
            zones.append(Zone(
                zone_id=zone_id, on=group.is_on(), damper=group.status.damp,
                temperature=temperature, reported_at=reported_at, target=zone.target,
            ))
        others = tuple(
            group.status.damp for zone_id, group in groups.items()
            if (zone_id not in controlled or zone_id in held) and group.is_on()
            and not (zone_id == spill and spill_damper is not None)
        )
        mode = _MODES.get(aircon.status.mode, Mode.OTHER)
        return Snapshot(
            now=now,
            aircon=Aircon(on=aircon.is_on(), connected=self.client.connected, mode=mode),
            zones=tuple(zones),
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
