"""Runs room control inside Home Assistant (#23, #24).

Builds a snapshot from the client and from the room sensors' states, runs the
logic in room_control.py and keeps the results for the room control sensors.
Ticks on a timer and whenever a mapped room sensor changes.

With the Room control switch on, it sends each recommended damper change to
its zone (#24). That is the only command it sends: never a zone's power, and
never the set-point, which stays a suggestion. Nothing is sent while the
switch is off, while a pause holds, before a fresh status has arrived since
start-up or the last reconnect, or to a zone whose damper was changed by hand
within the manual hold time.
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
    Aircon,
    Mode,
    Reason,
    SetpointState,
    Settings,
    Snapshot,
    Zone,
    ZoneState,
    _aircon_pause,
    supervise,
    tick,
)

_LOGGER = logging.getLogger(__name__)

TICK_INTERVAL = timedelta(seconds=60)

OFF = "off"
ADVISORY = "advisory"
ACTIVE = "active"
PAUSED = "paused"

# The controller's damper step: every damper sent is a multiple of it.
DAMPER_STEP = 5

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
        self.setpoint: SetpointAdvice | None = None
        self.status = OFF
        self.reason: Reason | None = None
        self._zone_state: dict[int, ZoneState] = {}
        self._setpoint_state = SetpointState()
        self._last_setpoint: int | None = None
        self._unsubscribe: list[Callable[[], None]] = []
        self._listeners: list[Callable[[], None]] = []
        self._seen: dict[int, int] = {}  # each controlled zone's damper at the last tick
        self._sent: dict[int, int] = {}  # the damper last sent to a zone, until the zone changes
        self._hold_until: dict[int, float] = {}  # manual hold, by zone id
        self._send_failing = False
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
        off ends any manual hold. Restoring the switch on at start-up sends
        nothing until a fresh status arrives (see `_has_fresh_status`)."""
        self.enabled = enabled
        if not enabled:
            self._hold_until.clear()
        self.tick()

    @callback
    def _on_timer(self, _now) -> None:
        self.tick()

    @callback
    def _on_sensor(self, _event) -> None:
        self.tick()

    @callback
    def _on_connection(self) -> None:
        """Connected or disconnected: the statuses held now are old."""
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
        and with it on, sends the damper changes."""
        aircon = self.client.aircons_by_id[self.ac_id]
        now = self._clock()
        held = self._held_zones(now)
        snapshot = self._snapshot(aircon, now, held)
        controlling = (
            self.enabled and _aircon_pause(snapshot.aircon) is None and self._has_fresh_status()
        )

        previous = self._zone_state
        recommendations, zone_state = tick(snapshot, previous, self.settings.config)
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

        # Only a damper actually sent starts the rate limit: a suggestion that
        # wasn't sent must not hold back the next one.
        self._zone_state = {
            zone_id: state if zone_id in sent
            else replace(state, last_change=previous.get(zone_id, ZoneState()).last_change)
            for zone_id, state in zone_state.items()
        }
        self.setpoint = self._supervise(snapshot)
        self.status, self.reason = self._status(snapshot)
        for listener in list(self._listeners):
            listener()

    def _held_zones(self, now: float) -> set[int]:
        """Watch each controlled zone's damper. A change the runner didn't
        send came from the console or the app: while the switch is on, the
        zone is held for the manual hold time. Returns the zones held now."""
        groups = self.client.groups_by_id
        for zone_id in self.settings.controlled_zones:
            group = groups.get(zone_id)
            if group is None:
                continue
            damper = group.status.damp
            seen = self._seen.get(zone_id)
            self._seen[zone_id] = damper
            if seen is None or damper == seen:
                continue
            if damper == self._sent.pop(zone_id, None):
                continue  # the controller echoing the runner's own change
            if self.enabled:
                self._hold_until[zone_id] = now + self.settings.manual_hold
        self._hold_until = {z: until for z, until in self._hold_until.items() if until > now}
        return {z for z in self._hold_until if z in groups and z in self.settings.controlled_zones}

    def _send_damper(self, zone: Zone, damper: int) -> bool:
        """Send one zone's new damper, as `_damper_to_send` gives it. Only
        the damper: the zone's power is left as it is. Returns whether
        anything was sent. A value already sent and not yet echoed is still
        in flight, so it isn't sent again (a failed send drops its record)."""
        value = _damper_to_send(damper)
        if value == zone.damper or self._sent.get(zone.zone_id) == value:
            return False
        group = self.client.groups_by_id[zone.zone_id]
        self._sent[zone.zone_id] = value
        self.hass.async_create_task(
            self._async_set_damp(zone.zone_id, group, value),
            f"AirTouch room control zone {zone.zone_id} damper")
        return True

    async def _async_set_damp(self, zone_id: int, group, value: int) -> None:
        """A failed send is logged once until a send succeeds, and not
        retried here: the rate limit lets a later tick try again. A failed
        send usually doesn't reach the controller, so its record goes and a
        change to that value is a manual change. If it did reach it, its echo
        starts a hold: the fail-safe outcome. The record goes only if it still
        holds this send's value: a newer send to the zone keeps its own."""
        try:
            await group.set_damp(value)
        except Exception as err:
            if self._sent.get(zone_id) == value:
                del self._sent[zone_id]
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

    def _supervise(self, snapshot: Snapshot) -> SetpointAdvice | None:
        current = self._current_setpoint()
        if current is None:
            return None
        changed = self._last_setpoint is not None and current != self._last_setpoint
        applied = (
            changed and self.setpoint is not None and self.setpoint.change
            and current == self.setpoint.suggested
        )
        if not self.enabled or self.baseline is None:
            self.baseline = current
        elif changed and not applied:
            # Changed, and not to what the logic suggested: a manual change.
            self.baseline = current
        if applied:
            # The suggestion was applied: restart the timers, as a move does.
            self._setpoint_state = SetpointState()
        self._last_setpoint = current

        # Nothing is applied in advisory mode, so a suggested move must not
        # restart the timers: the suggestion stays until it is applied or no
        # longer holds, and other rooms' timers keep running meanwhile.
        rec, self._setpoint_state = supervise(
            snapshot, current, self.baseline, self._setpoint_state, self.settings.config,
            restart_timers=False)
        suggested = current if rec.setpoint is None else rec.setpoint
        return SetpointAdvice(current, suggested, rec.setpoint is not None, rec.reason)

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
        the airflow floor like an uncontrolled zone's."""
        groups = self.client.groups_by_id
        controlled = self.settings.controlled_zones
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
        )
        mode = _MODES.get(aircon.status.mode, Mode.OTHER)
        return Snapshot(
            now=now,
            aircon=Aircon(on=aircon.is_on(), connected=self.client.connected, mode=mode),
            zones=tuple(zones),
            other_dampers=others,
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
