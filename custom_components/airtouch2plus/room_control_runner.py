"""Runs room control inside Home Assistant (#23). Advisory only.

Builds a snapshot from the client and from the room sensors' states, runs the
logic in room_control.py and keeps the results for the advisory sensors.
Ticks on a timer and whenever a mapped room sensor changes.

It never sends anything to the aircon: no damper, set-point or other command.
"""
from __future__ import annotations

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

TICK_INTERVAL = timedelta(seconds=60)

OFF = "off"
ADVISORY = "advisory"
PAUSED = "paused"

# Reasons that mean the zone isn't being controlled at the moment.
PAUSE_REASONS = frozenset({
    Reason.AIRCON_OFF, Reason.DISCONNECTED, Reason.MODE_NOT_SERVED,
    Reason.ZONE_OFF, Reason.SENSOR_STALE,
})

# Everything else (auto before it picks a side, dry, fan) is not served.
_MODES = {AcMode.COOL: Mode.COOL, AcMode.AUTO_COOL: Mode.COOL,
          AcMode.HEAT: Mode.HEAT, AcMode.AUTO_HEAT: Mode.HEAT}


@dataclass(frozen=True)
class ZoneAdvice:
    """`suggested` is the recommended damper, or the current one when the
    logic recommends no change (`change` False)."""

    zone_id: int
    current: int
    suggested: int
    change: bool
    reason: Reason

    @property
    def status(self) -> str:
        return PAUSED if self.reason in PAUSE_REASONS else ADVISORY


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

    def start(self) -> None:
        """Tick on the timer and when a mapped room sensor changes."""
        self._unsubscribe.append(
            async_track_time_interval(self.hass, self._on_timer, TICK_INTERVAL))
        sensors = [zone.sensor for zone in self.settings.controlled_zones.values()]
        if sensors:
            self._unsubscribe.append(
                async_track_state_change_event(self.hass, sensors, self._on_sensor))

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
        off, the baseline follows the set-point (see `_supervise`)."""
        self.enabled = enabled
        self.tick()

    @callback
    def _on_timer(self, _now) -> None:
        self.tick()

    @callback
    def _on_sensor(self, _event) -> None:
        self.tick()

    @callback
    def tick(self) -> None:
        """One control step. Computes advice whether the switch is on or off."""
        aircon = self.client.aircons_by_id[self.ac_id]
        snapshot = self._snapshot(aircon)

        recommendations, zone_state = tick(snapshot, self._zone_state, self.settings.config)
        # Nothing is applied in advisory mode, so no change was made: the rate
        # limit must not hold back the next suggestion.
        self._zone_state = {z: replace(s, last_change=None) for z, s in zone_state.items()}
        self.zones = {}
        for zone in snapshot.zones:
            rec = recommendations[zone.zone_id]
            # No change (damper None) shows the current damper: the airflow
            # floor can give a reason without a change.
            suggested = zone.damper if rec.damper is None else rec.damper
            self.zones[zone.zone_id] = ZoneAdvice(
                zone.zone_id, zone.damper, suggested, rec.damper is not None, rec.reason)

        self.setpoint = self._supervise(snapshot)
        self.status, self.reason = self._status(snapshot)
        for listener in list(self._listeners):
            listener()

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
        if not any(advice.status == ADVISORY for advice in self.zones.values()):
            return PAUSED, next(iter(reasons)) if len(reasons) == 1 else Reason.NO_ROOMS
        return ADVISORY, None

    def _snapshot(self, aircon) -> Snapshot:
        groups = self.client.groups_by_id
        controlled = self.settings.controlled_zones
        zones = []
        for zone_id, zone in controlled.items():
            group = groups.get(zone_id)
            if group is None:
                continue
            temperature, reported_at = self._room(zone.sensor)
            zones.append(Zone(
                zone_id=zone_id, on=group.is_on(), damper=group.status.damp,
                temperature=temperature, reported_at=reported_at, target=zone.target,
            ))
        others = tuple(
            group.status.damp for zone_id, group in groups.items()
            if zone_id not in controlled and group.is_on()
        )
        mode = _MODES.get(aircon.status.mode, Mode.OTHER)
        return Snapshot(
            now=self._clock(),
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
