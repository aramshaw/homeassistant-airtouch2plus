"""Room control: room temperature drives each zone's damper (#20).

Pure logic. No Home Assistant or airtouch2 imports, no I/O, nothing sent
anywhere. The caller passes a snapshot and the state from the previous call;
`tick` returns a recommendation per controlled zone and the new state.

Each zone runs a PI loop on its room temperature. The integrator starts at
the zone's current damper, so a fresh controller moves the damper by the
proportional term only.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum
from math import ceil
from typing import Mapping

_EPSILON = 1e-9


class Mode(Enum):
    """The aircon's mode, as far as room control cares."""

    COOL = "cool"
    HEAT = "heat"
    OTHER = "other"


class Reason(Enum):
    """Why a zone got the recommendation it did."""

    ADJUSTED = "adjusted"
    AIRFLOW_FLOOR = "airflow_floor"
    IN_DEADBAND = "in_deadband"
    WITHIN_STEP = "within_step"
    RATE_LIMITED = "rate_limited"
    AIRCON_OFF = "aircon_off"
    DISCONNECTED = "disconnected"
    MODE_NOT_SERVED = "mode_not_served"
    ZONE_OFF = "zone_off"
    SENSOR_STALE = "sensor_stale"


@dataclass(frozen=True)
class Config:
    """Tuning. Conservative placeholders until the options screen sets them.

    Gains are in damper % per °C (Kp) and % per °C per second (Ki).
    """

    kp_cool: float = 10.0
    ki_cool: float = 0.02
    kp_heat: float = 10.0
    ki_heat: float = 0.02
    deadband: float = 0.3  # °C either side of target
    min_interval: float = 300.0  # seconds between changes to one zone
    step: int = 5  # damper %
    zone_min: int = 30  # damper %
    airflow_floor: int = 100  # total damper % across zones that are on
    stale_after: float = 900.0  # seconds


@dataclass(frozen=True)
class Aircon:
    on: bool
    connected: bool
    mode: Mode


@dataclass(frozen=True)
class Zone:
    """A controlled zone. `reported_at` is when the room sensor last reported."""

    zone_id: int
    on: bool
    damper: int
    temperature: float | None
    reported_at: float | None
    target: float


@dataclass(frozen=True)
class Snapshot:
    """One tick's inputs. `now` is monotonic seconds.

    `other_dampers` holds the damper % of every zone that is on but not
    controlled here; they count towards the airflow floor.
    """

    now: float
    aircon: Aircon
    zones: tuple[Zone, ...]
    other_dampers: tuple[int, ...] = ()


@dataclass(frozen=True)
class ZoneState:
    """What a zone carries between ticks. `integral` is None while paused."""

    integral: float | None = None
    last_tick: float | None = None
    last_change: float | None = None


@dataclass(frozen=True)
class Recommendation:
    """`damper` is the new setting, or None for no change."""

    zone_id: int
    damper: int | None
    reason: Reason


def tick(
    snapshot: Snapshot,
    state: Mapping[int, ZoneState],
    config: Config = Config(),
) -> tuple[dict[int, Recommendation], dict[int, ZoneState]]:
    """Run one control step. Returns (recommendations, new state), both by zone id."""
    now = snapshot.now
    aircon_pause = _aircon_pause(snapshot.aircon)
    new_state: dict[int, ZoneState] = {}
    reasons: dict[int, Reason] = {}
    proposed: dict[int, int] = {}  # zones that are on: the setting we'd leave them at
    demand: dict[int, float] = {}  # active zones only: positive wants more air

    for zone in snapshot.zones:
        zs = state.get(zone.zone_id, ZoneState())
        if zone.on:
            proposed[zone.zone_id] = zone.damper
        pause = aircon_pause or _zone_pause(zone, now, config)
        if pause is not None:
            reasons[zone.zone_id] = pause
            new_state[zone.zone_id] = replace(zs, integral=None, last_tick=None)
            continue

        error = _demand(snapshot.aircon.mode, zone)
        demand[zone.zone_id] = error
        integral = zone.damper if zs.integral is None else zs.integral
        dt = 0.0 if zs.last_tick is None else max(0.0, now - zs.last_tick)

        if abs(error) <= config.deadband + _EPSILON:
            reasons[zone.zone_id] = Reason.IN_DEADBAND
            new_state[zone.zone_id] = replace(zs, integral=integral, last_tick=now)
            continue

        kp, ki = _gains(snapshot.aircon.mode, config)
        unclamped = integral + kp * error
        saturated = (error > 0 and unclamped >= 100) or (error < 0 and unclamped <= config.zone_min)
        if not saturated:
            integral += ki * error * dt
        target = _quantise(integral + kp * error, config)
        new_state[zone.zone_id] = replace(zs, integral=integral, last_tick=now)

        if target == zone.damper:
            reasons[zone.zone_id] = Reason.WITHIN_STEP
        elif zs.last_change is not None and now - zs.last_change < config.min_interval:
            reasons[zone.zone_id] = Reason.RATE_LIMITED
        else:
            reasons[zone.zone_id] = Reason.ADJUSTED
            proposed[zone.zone_id] = target

    if aircon_pause is None:
        _apply_airflow_floor(proposed, demand, reasons, snapshot.other_dampers, config)

    recommendations: dict[int, Recommendation] = {}
    for zone in snapshot.zones:
        value = proposed.get(zone.zone_id, zone.damper)
        change = value if value != zone.damper else None
        recommendations[zone.zone_id] = Recommendation(zone.zone_id, change, reasons[zone.zone_id])
        if change is not None:
            new_state[zone.zone_id] = replace(new_state[zone.zone_id], last_change=now)
    return recommendations, new_state


def _aircon_pause(aircon: Aircon) -> Reason | None:
    if not aircon.connected:
        return Reason.DISCONNECTED
    if not aircon.on:
        return Reason.AIRCON_OFF
    if aircon.mode is Mode.OTHER:
        return Reason.MODE_NOT_SERVED
    return None


def _zone_pause(zone: Zone, now: float, config: Config) -> Reason | None:
    if not zone.on:
        return Reason.ZONE_OFF
    if (
        zone.temperature is None
        or zone.reported_at is None
        or now - zone.reported_at > config.stale_after
    ):
        return Reason.SENSOR_STALE
    return None


def _demand(mode: Mode, zone: Zone) -> float:
    """Signed error: positive means the room wants more air."""
    if mode is Mode.COOL:
        return zone.temperature - zone.target
    return zone.target - zone.temperature


def _gains(mode: Mode, config: Config) -> tuple[float, float]:
    if mode is Mode.COOL:
        return config.kp_cool, config.ki_cool
    return config.kp_heat, config.ki_heat


def _lowest(config: Config) -> int:
    return ceil(config.zone_min / config.step) * config.step


def _quantise(value: float, config: Config) -> int:
    stepped = round(value / config.step) * config.step
    return int(min(100, max(_lowest(config), stepped)))


def _apply_airflow_floor(
    proposed: dict[int, int],
    demand: dict[int, float],
    reasons: dict[int, Reason],
    other_dampers: tuple[int, ...],
    config: Config,
) -> None:
    """Raise active zones a step at a time, most under-served first, until the
    total across zones that are on meets the floor. Overrides the rate limit
    and the deadband: the floor protects the aircon."""
    total = sum(proposed.values()) + sum(other_dampers)
    while total < config.airflow_floor:
        candidates = [z for z in demand if proposed[z] < 100]
        if not candidates:
            return
        zone_id = max(candidates, key=lambda z: (demand[z], -z))
        # Next step-grid value above the current setting, never below the
        # zone minimum: a zone can sit below the minimum or off the grid.
        next_step = (proposed[zone_id] // config.step + 1) * config.step
        raised = min(100, max(_lowest(config), next_step))
        total += raised - proposed[zone_id]
        proposed[zone_id] = raised
        reasons[zone_id] = Reason.AIRFLOW_FLOOR
