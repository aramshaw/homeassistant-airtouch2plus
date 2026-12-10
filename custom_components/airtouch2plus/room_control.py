"""Room control: room temperature drives each zone's damper (#20).

Pure logic. No Home Assistant or airtouch2 imports, no I/O, nothing sent
anywhere. The caller passes a snapshot and the state from the previous call;
`tick` returns a recommendation per controlled zone and the new state.

Each zone runs a PI loop on its room temperature. The integrator starts at
the zone's current damper, so a fresh controller moves the damper by the
proportional term only.

`supervise` is the outer loop (#21). When dampers alone can't bring a room to
target, it recommends moving the aircon's set-point a whole degree at a time,
within a band around a baseline the caller supplies.

`config_from_options` reads the options screen's values (#22);
`only_targets_changed` tells a target-only change from any other (#54).
"""
from __future__ import annotations

from dataclasses import dataclass, field, fields, replace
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
    # Set-point supervisor (#21)
    ROOM_SHORT = "room_short"
    SATISFIED = "satisfied"
    AT_BASELINE = "at_baseline"
    AT_LIMIT = "at_limit"
    NO_ROOMS = "no_rooms"
    HOLDING = "holding"
    SPILL_LIFT = "spill_lift"  # past the baseline the comfortable way, while the floor adds opening (#93)
    RELAXED_RETURN = "relaxed_return"  # back towards the baseline while a room keeps getting colder (#100)
    # Set by the runner, not by this logic (#24)
    MANUAL_HOLD = "manual_hold"
    WAITING_FOR_STATUS = "waiting_for_status"


OLD_STALE_AFTER = 900.0  # the default before #68; a stored 900 means "never changed"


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
    # A backstop for a sensor that is still "available" but silent. Sensors
    # that report only on change can be quiet for hours in a steady room.
    stale_after: float = 21600.0  # seconds
    # A saved value is kept as it is: only unsaved installs get these (#25).
    short_threshold: float = 0.5  # °C beyond target, the wrong way, that counts as short
    short_time: float = 600.0  # seconds a room must stay short
    satisfied_time: float = 1200.0  # seconds every room must stay satisfied
    setpoint_step: int = 1  # °C per set-point move
    max_offset: int = 3  # °C either side of baseline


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
    """One tick's inputs. `now` is wall-clock (epoch) seconds.

    It must be on the same clock as `Zone.reported_at`, so the two compare
    correctly.

    `other_dampers` holds the damper % of every zone that is on but not
    controlled here; they count towards the airflow floor.

    `spill_zone` is the zone the airflow floor opens first (#93), while it is
    on and room control may move it. When it isn't controlled, its damper is
    `spill_damper`, not in `other_dampers`.
    """

    now: float
    aircon: Aircon
    zones: tuple[Zone, ...]
    other_dampers: tuple[int, ...] = ()
    spill_zone: int | None = None
    spill_damper: int | None = None


@dataclass(frozen=True)
class ZoneState:
    """What a zone carries between ticks. `integral` is None while paused.
    `floor_raised` marks the zone the airflow floor holds up (#75).
    `spill_base` is an uncontrolled spill zone's own damper while the floor
    holds it further open, kept until the zone reports it again (#93)."""

    integral: float | None = None
    last_tick: float | None = None
    last_change: float | None = None
    floor_raised: bool = False
    spill_base: int | None = None


@dataclass(frozen=True)
class Recommendation:
    """`damper` is the new setting, or None for no change."""

    zone_id: int
    damper: int | None
    reason: Reason


@dataclass(frozen=True)
class SetpointState:
    """What the supervisor carries between ticks.

    `short_since` maps a zone id to when it started being short. Timers are
    cleared by a pause and restarted by every set-point move. The lift (#93)
    has a timer of its own, so it waits a full satisfied time of its own
    conditions. So does the relaxed move back (#100): `relaxed_from` holds
    each room's demand when its wait started, for the trend check.
    """

    short_since: Mapping[int, float] = field(default_factory=dict)
    satisfied_since: float | None = None
    lift_since: float | None = None
    relaxed_since: float | None = None
    relaxed_from: Mapping[int, float] = field(default_factory=dict)


@dataclass(frozen=True)
class SetpointRecommendation:
    """`setpoint` is the new whole-degree set-point, or None for no change."""

    setpoint: int | None
    reason: Reason


SETPOINT_MIN = 10  # the aircon's limits (AcControl)
SETPOINT_MAX = 35

# The controller's damper step: every damper sent is a multiple of it, and
# so is the damper step setting (#71).
DAMPER_STEP = 5

# The set-point lifts past the baseline only while every room's damper is at
# or below this: the dampers then have room to open for the warmer air
# (cooler, heating) (#93).
HEADROOM = 80

# The relaxed move back's trend check (#100): over its wait, a cold room has
# moved at least this much further past its target the comfortable way, and
# no room this much or more towards short. °C.
TREND = 0.3

# Keys in the config entry's options (#22). Tuning values are stored under
# Config's field names. Defined here, beside the parser, and re-exported by
# const.py: this module can't import the package.
CONF_ZONES = "zones"  # {"<zone id>": {CONF_SENSOR: entity id, CONF_TARGET: °C}}
CONF_SENSOR = "sensor"
CONF_TARGET = "target"
CONF_MANUAL_HOLD = "manual_hold"  # minutes
CONF_SPILL_ZONE = "spill_zone"  # a zone id as a string, or SPILL_NONE (#93)
SPILL_NONE = "none"


@dataclass(frozen=True)
class ZoneSettings:
    """A zone's options. A zone with no sensor is not controlled."""

    sensor: str | None = None
    target: float = 22.0


@dataclass(frozen=True)
class Settings:
    """Everything the options screen sets. `manual_hold` is in seconds."""

    config: Config = Config()
    zones: Mapping[int, ZoneSettings] = field(default_factory=dict)
    manual_hold: float = 3600.0  # how long a manual change wins over room control
    spill_zone: int | None = None  # the zone the airflow floor opens first (#93)

    @property
    def controlled_zones(self) -> dict[int, ZoneSettings]:
        return {zone_id: zone for zone_id, zone in self.zones.items() if zone.sensor}


def config_from_options(options: Mapping) -> Settings:
    """Build the settings from a config entry's options, with defaults for
    anything missing. Zone ids are string keys in the stored options."""
    defaults = Config()
    tuning = {
        f.name: type(getattr(defaults, f.name))(options[f.name])
        for f in fields(Config)
        if f.name in options
    }
    if tuning.get("stale_after") == OLD_STALE_AFTER:
        del tuning["stale_after"]  # saved as the old default: use the new one (#68)
    if "step" in tuning:
        # Saved before the step had to be a multiple of 5 (#71): the nearest
        # one, at least 5, so the logic rounds as the runner sends (#72).
        tuning["step"] = max(DAMPER_STEP, DAMPER_STEP * round(tuning["step"] / DAMPER_STEP))
    zones = {
        int(zone_id): ZoneSettings(
            sensor=values.get(CONF_SENSOR),
            target=float(values.get(CONF_TARGET, ZoneSettings.target)),
        )
        for zone_id, values in options.get(CONF_ZONES, {}).items()
    }
    manual_hold = (
        float(options[CONF_MANUAL_HOLD]) * 60 if CONF_MANUAL_HOLD in options else Settings.manual_hold
    )
    spill = options.get(CONF_SPILL_ZONE)
    return Settings(
        config=replace(defaults, **tuning), zones=zones, manual_hold=manual_hold,
        spill_zone=None if spill in (None, "", SPILL_NONE) else int(spill),
    )


def only_targets_changed(old: Settings, new: Settings) -> bool:
    """True when `new` differs from `old` in zone targets and nothing else
    (#54): such a change can go to the running room control without a reload."""
    if old == new:
        return False

    def without_targets(settings: Settings) -> Settings:
        return replace(settings, zones={
            zone_id: replace(zone, target=ZoneSettings.target) for zone_id, zone in settings.zones.items()
        })

    return without_targets(old) == without_targets(new)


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
        lowest = _lowest(config)
        unclamped = integral + kp * error
        saturated = (error > 0 and unclamped >= 100) or (error < 0 and unclamped <= lowest)
        if not saturated:
            integral += ki * error * dt
        # Never past what the output can reach, even by one tick's worth.
        integral = min(100.0, max(float(lowest), integral))
        target = _quantise(integral + kp * error, config)
        new_state[zone.zone_id] = replace(zs, integral=integral, last_tick=now)

        if target == zone.damper:
            reasons[zone.zone_id] = Reason.WITHIN_STEP
        elif zs.last_change is not None and now - zs.last_change < config.min_interval:
            reasons[zone.zone_id] = Reason.RATE_LIMITED
        else:
            reasons[zone.zone_id] = Reason.ADJUSTED
            proposed[zone.zone_id] = target

    # A spill zone that isn't controlled starts from its own damper: the one
    # it had before the floor opened it (#93).
    spill = snapshot.spill_zone
    spill_alone = spill is not None and snapshot.spill_damper is not None
    if spill_alone:
        spill_state = state.get(spill, ZoneState())
        base = snapshot.spill_damper if spill_state.spill_base is None else spill_state.spill_base
        new_state[spill] = spill_state

    if aircon_pause is None:
        if spill_alone:
            proposed[spill] = base
        held = {z for z in demand if state.get(z, ZoneState()).floor_raised}
        first = spill if spill in proposed and (spill_alone or spill in demand) else None
        raised = _apply_airflow_floor(proposed, demand, reasons, snapshot.other_dampers, config, held, first)
        # The floor's zone stays its zone until its damper is back at the
        # lowest setting. A pause leaves the mark as it is.
        for zone_id in demand:
            keep = zone_id in raised or (zone_id in held and proposed[zone_id] > _lowest(config))
            new_state[zone_id] = replace(new_state[zone_id], floor_raised=keep)

    recommendations: dict[int, Recommendation] = {}
    if spill_alone and aircon_pause is None:
        # It goes back to its own damper once the floor no longer needs the
        # opening. Its own damper is kept until the zone reports it: the send
        # may not go out (switch off) or may not take.
        value = proposed.pop(spill)
        back = value == base and snapshot.spill_damper == base
        new_state[spill] = replace(new_state[spill], spill_base=None if back else base)
        if value != snapshot.spill_damper:
            recommendations[spill] = Recommendation(spill, value, Reason.AIRFLOW_FLOOR)
    for zone in snapshot.zones:
        value = proposed.get(zone.zone_id, zone.damper)
        change = value if value != zone.damper else None
        recommendations[zone.zone_id] = Recommendation(zone.zone_id, change, reasons[zone.zone_id])
        if change is not None:
            new_state[zone.zone_id] = replace(new_state[zone.zone_id], last_change=now)
    return recommendations, new_state


def supervise(
    snapshot: Snapshot,
    setpoint: int,
    baseline: int,
    state: SetpointState = SetpointState(),
    config: Config = Config(),
    *,
    restart_timers: bool = True,
) -> tuple[SetpointRecommendation, SetpointState]:
    """Run one set-point step. `setpoint` is the aircon's current set-point and
    `baseline` the one Auto started from (or the last manual change).

    Rooms that are off or have a stale sensor are ignored. The caller applies a
    recommendation and passes the aircon's set-point on the next call; a move
    restarts the timers, so an unechoed move is not repeated early. A caller
    that only shows the move passes `restart_timers=False`: the timers keep
    running, and it restarts them itself when the move is applied.
    """
    now = snapshot.now
    pause = _aircon_pause(snapshot.aircon)
    if pause is not None:
        return SetpointRecommendation(None, pause), SetpointState()

    mode = snapshot.aircon.mode
    rooms = [z for z in snapshot.zones if _zone_pause(z, now, config) is None]
    if not rooms:
        return SetpointRecommendation(None, Reason.NO_ROOMS), SetpointState()

    short_since = {
        z.zone_id: state.short_since.get(z.zone_id, now)
        for z in rooms
        if z.damper >= 100 and _demand(mode, z) > config.short_threshold + _EPSILON
    }
    # Satisfied mirrors short: every room more than the short threshold past
    # its target the comfortable way, so the set-point doesn't swing between
    # two degrees when the right one lies between them (#76). A damper counts as near the lowest setting as far
    # as the airflow floor needs it: the floor, not the room, is why it is
    # open (#75).
    near_minimum = _lowest(config) + config.step
    satisfied = all(
        _demand(mode, z) < -config.short_threshold - _EPSILON
        and z.damper <= max(near_minimum, _floor_need(snapshot, z, config))
        for z in rooms
    )
    baseline = min(SETPOINT_MAX, max(SETPOINT_MIN, baseline))
    lower = max(SETPOINT_MIN, baseline - config.max_offset)
    upper = min(SETPOINT_MAX, baseline + config.max_offset)

    # The lift (#93): at or past the baseline the comfortable way (up when
    # cooling, down when heating), while the airflow floor adds opening, every
    # room at its target or past it the comfortable way, and every room's
    # damper with room to open for the warmer (cooler, heating) air.
    way = 1 if mode is Mode.COOL else -1
    lift = (
        (setpoint - baseline) * way >= 0
        and _floor_holding(snapshot, config)
        and all(_demand(mode, z) <= _EPSILON and z.damper <= HEADROOM for z in rooms)
    )
    # The relaxed move back (#100): short of the baseline (below it when
    # cooling, above it when heating), no room short, none more than the
    # deadband warmer (cooler, heating) than its target, and a cold room: more
    # than the short threshold past its target the comfortable way, with its
    # damper near the lowest setting. A room the airflow floor holds open
    # doesn't count: the floor, not the set-point, is why it is cold.
    demands = {z.zone_id: _demand(mode, z) for z in rooms}
    cold = {
        z.zone_id for z in rooms
        if demands[z.zone_id] < -config.short_threshold - _EPSILON and z.damper <= near_minimum
    }
    relaxed = (
        (setpoint - baseline) * way < 0
        and not short_since
        and all(d <= config.deadband + _EPSILON for d in demands.values())
        and bool(cold)
    )
    satisfied_since = (state.satisfied_since if state.satisfied_since is not None else now) if satisfied else None
    lift_since = (state.lift_since if state.lift_since is not None else now) if lift else None
    if not relaxed:
        relaxed_since, relaxed_from = None, {}
    elif state.relaxed_since is None:
        relaxed_since, relaxed_from = now, demands
    else:
        # A room missing when the wait started (paused then) starts from its
        # first reading; a room present at the start keeps its start value.
        relaxed_since, relaxed_from = state.relaxed_since, {**demands, **state.relaxed_from}
    carried = SetpointState(short_since, satisfied_since, lift_since, relaxed_since, relaxed_from)

    if any(now - since >= config.short_time for since in short_since.values()):
        if mode is Mode.COOL:
            target = max(lower, setpoint - config.setpoint_step)
            moved = target < setpoint
        else:
            target = min(upper, setpoint + config.setpoint_step)
            moved = target > setpoint
        if not moved:
            return SetpointRecommendation(None, Reason.AT_LIMIT), carried
        return _moved(target, Reason.ROOM_SHORT, rooms, now, carried, restart_timers, demands)

    if lift_since is not None and now - lift_since >= config.satisfied_time:
        target = min(upper, max(lower, setpoint + way * config.setpoint_step))
        if (target - setpoint) * way <= 0:
            return SetpointRecommendation(None, Reason.AT_LIMIT), carried
        return _moved(target, Reason.SPILL_LIFT, rooms, now, carried, restart_timers, demands)

    # While the lift's conditions hold, the lift wins: no move back meanwhile.
    if not lift and satisfied_since is not None and now - satisfied_since >= config.satisfied_time:
        if setpoint == baseline:
            return SetpointRecommendation(None, Reason.AT_BASELINE), carried
        if setpoint > baseline:
            target = max(baseline, setpoint - config.setpoint_step)
        else:
            target = min(baseline, setpoint + config.setpoint_step)
        return _moved(target, Reason.SATISFIED, rooms, now, carried, restart_timers, demands)

    if relaxed_since is not None and now - relaxed_since >= 2 * config.satisfied_time:
        # The trend check, against the demands when the wait started. The
        # neediest room at its target and another cold looks the same on a
        # settled hot afternoon as on a cooling night; only the night has a
        # cold room getting colder.
        drift = {z: d - relaxed_from[z] for z, d in demands.items()}
        colder = any(drift[z] <= -TREND + _EPSILON for z in cold)
        warmer = any(change >= TREND - _EPSILON for change in drift.values())
        if colder and not warmer:
            step = setpoint + way * config.setpoint_step
            target = min(baseline, step) if way > 0 else max(baseline, step)
            return _moved(target, Reason.RELAXED_RETURN, rooms, now, carried, restart_timers, demands)
        # No trend over this wait: the next one starts from here.
        carried = replace(carried, relaxed_since=now, relaxed_from=demands)

    return SetpointRecommendation(None, Reason.HOLDING), carried


def _moved(
    target: int, reason: Reason, rooms: list[Zone], now: float,
    carried: SetpointState, restart_timers: bool, demands: Mapping[int, float],
) -> tuple[SetpointRecommendation, SetpointState]:
    """A move restarts every timer that is still running, unless the caller
    only shows it (`restart_timers` False): then the timers carry on. The
    relaxed move back's wait restarts from the demands at the move."""
    if not restart_timers:
        return SetpointRecommendation(target, reason), carried
    return SetpointRecommendation(target, reason), SetpointState(
        short_since={z.zone_id: now for z in rooms}, satisfied_since=now, lift_since=now,
        relaxed_since=now, relaxed_from=demands,
    )


def _aircon_pause(aircon: Aircon) -> Reason | None:
    if not aircon.connected:
        return Reason.DISCONNECTED
    if not aircon.on:
        return Reason.AIRCON_OFF
    if aircon.mode is Mode.OTHER:
        return Reason.MODE_NOT_SERVED
    return None


def sensor_stale(
    temperature: float | None, reported_at: float | None, now: float, config: Config
) -> bool:
    """A room reading room control can't use: none, or older than `stale_after`."""
    return temperature is None or reported_at is None or now - reported_at > config.stale_after


def _zone_pause(zone: Zone, now: float, config: Config) -> Reason | None:
    if not zone.on:
        return Reason.ZONE_OFF
    if sensor_stale(zone.temperature, zone.reported_at, now, config):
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


def _floor_need(snapshot: Snapshot, zone: Zone, config: Config) -> int:
    """The damper the airflow floor needs from one zone, given the dampers of
    every other zone that is on (controlled or not), rounded up to the step."""
    others = _open_total(snapshot) - (zone.damper if zone.on else 0)
    return ceil((config.airflow_floor - others) / config.step) * config.step


def _open_total(snapshot: Snapshot) -> int:
    """The total damper across every zone that is on, controlled or not."""
    spill = snapshot.spill_damper or 0
    return sum(snapshot.other_dampers) + spill + sum(z.damper for z in snapshot.zones if z.on)


def _floor_holding(snapshot: Snapshot, config: Config) -> bool:
    """The airflow floor is adding opening: the zones that are on add up to
    less than one damper step over it, so no damper can close a step without
    the floor opening one again (#93)."""
    return _open_total(snapshot) < config.airflow_floor + config.step


def _apply_airflow_floor(
    proposed: dict[int, int],
    demand: dict[int, float],
    reasons: dict[int, Reason],
    other_dampers: tuple[int, ...],
    config: Config,
    held: set[int],
    spill: int | None = None,
) -> set[int]:
    """Raise zones a step at a time until the total across zones that are on
    meets the floor. Overrides the rate limit and the deadband: the floor
    protects the aircon. Returns the zones it raised.

    The spill zone, if any, is raised first, until it is fully open (#93).
    Then a zone the floor already holds up (`held`) is raised first, so the
    floor doesn't swap zones each time demands shift slightly (#75).
    Otherwise the most under-served zone goes first, the lowest zone id on a
    tie."""
    raised: set[int] = set()
    total = sum(proposed.values()) + sum(other_dampers)
    while total < config.airflow_floor:
        if spill is not None and proposed[spill] < 100:
            zone_id = spill
        else:
            candidates = [z for z in demand if proposed[z] < 100]
            if not candidates:
                return raised
            zone_id = max(candidates, key=lambda z: (z in held, demand[z], -z))
        # Next step-grid value above the current setting, never below the
        # zone minimum: a zone can sit below the minimum or off the grid.
        next_step = (proposed[zone_id] // config.step + 1) * config.step
        value = min(100, max(_lowest(config), next_step))
        total += value - proposed[zone_id]
        proposed[zone_id] = value
        reasons[zone_id] = Reason.AIRFLOW_FLOOR
        raised.add(zone_id)
    return raised
