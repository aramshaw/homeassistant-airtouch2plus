"""Room control: room temperature drives each zone's damper (#20).

Pure logic. No Home Assistant or airtouch2 imports, no I/O, nothing sent
anywhere. The caller passes a snapshot and the state from the previous call;
`tick` returns a recommendation per controlled zone and the new state.

Each zone runs a PI loop on its room temperature. The integrator starts at
the zone's current damper, so a fresh controller moves the damper by the
proportional term only.

`supervise` is the outer loop (#21, #110). The room targets are the only
targets: the aircon's set-point starts at their average and moves a whole
degree at a time when the dampers alone can't bring the rooms to them. One set
of rules serves cooling and heating.

`config_from_options` reads the options screen's values (#22);
`only_targets_changed` tells a target-only change from any other (#54).
"""
from __future__ import annotations

from dataclasses import dataclass, field, fields, replace
from enum import Enum
from math import ceil, floor
from typing import Iterable, Mapping

_EPSILON = 1e-9


class Mode(Enum):
    """The aircon's mode, as far as room control cares."""

    COOL = "cool"
    HEAT = "heat"
    OTHER = "other"


class Reason(Enum):
    """Why a zone got the recommendation it did."""

    STARTED = "started"  # the start: dampers fully open, set-point at the average target (#110)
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
    # Set-point supervisor (#21, #110)
    ROOM_SHORT = "room_short"
    EASING_OFF = "easing_off"
    AT_LIMIT = "at_limit"
    NO_ROOMS = "no_rooms"
    HOLDING = "holding"
    # Set by the runner, not by this logic (#24)
    MANUAL_HOLD = "manual_hold"
    WAITING_FOR_STATUS = "waiting_for_status"


OLD_STALE_AFTER = 900.0  # the default before #68; a stored 900 means "never changed"


@dataclass(frozen=True)
class Config:
    """Tuning. A saved value is kept as it is: only unsaved ones get these.

    Gains are in damper % per °C (Kp) and % per °C per second (Ki). At the
    defaults a room 0.5 °C off target crosses its damper's range in about half
    an hour, no slower than the set-point moves (#110).
    """

    kp_cool: float = 20.0
    ki_cool: float = 0.07
    kp_heat: float = 20.0
    ki_heat: float = 0.07
    deadband: float = 0.3  # °C either side of target
    min_interval: float = 300.0  # seconds between changes to one zone
    step: int = 5  # damper %
    zone_min: int = 30  # damper %
    airflow_floor: int = 100  # total damper % across zones that are on
    # A backstop for a sensor that is still "available" but silent. Sensors
    # that report only on change can be quiet for hours in a steady room.
    stale_after: float = 21600.0  # seconds
    short_threshold: float = 0.5  # °C beyond target, either way, before the set-point may move
    setpoint_step: int = 1  # °C per set-point move
    max_offset: int = 3  # °C either side of the average room target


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
    """What the supervisor carries between ticks. `last_move` is when the
    set-point last moved, by room control or by hand: the caller sets it.
    `readings` holds each room's recent (time, temperature) readings, to tell
    whether it is still improving."""

    last_move: float | None = None
    readings: Mapping[int, tuple[tuple[float, float], ...]] = field(default_factory=dict)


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

# The set-point's pace (#110), seconds. After a move, the next one waits
# SETPOINT_WAIT and a new reading from the room that decides it, but no more
# than SETPOINT_WAIT_MAX: a steady sensor that only reports on change can stay
# silent for hours.
SETPOINT_WAIT = 1800.0
SETPOINT_WAIT_MAX = 3600.0

# A room that moved at least this far towards its target over SETPOINT_WAIT is
# still improving (#110). °C.
IMPROVING = 0.3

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
    *,
    start: bool = False,
) -> tuple[dict[int, Recommendation], dict[int, ZoneState]]:
    """Run one control step. Returns (recommendations, new state), both by zone id.
    `start` opens every active zone fully, and its loop carries on from there (#110)."""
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
        if start:
            reasons[zone.zone_id] = Reason.STARTED
            proposed[zone.zone_id] = 100
            new_state[zone.zone_id] = replace(zs, integral=100.0, last_tick=now)
            continue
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


def average_target(mode: Mode, zones: Iterable[Zone], now: float, config: Config = Config()) -> int | None:
    """The set-point a start uses, and the middle of the set-point's limits
    (#110): the average target of the zones that are on with a usable sensor,
    in whole degrees. A half goes the lower-effort way: up when cooling, down
    when heating. None with no such zone, or in a mode room control doesn't
    serve."""
    targets = [zone.target for zone in zones if _zone_pause(zone, now, config) is None]
    if not targets or mode is Mode.OTHER:
        return None
    average = sum(targets) / len(targets)
    return floor(average + 0.5 + _EPSILON) if mode is Mode.COOL else ceil(average - 0.5 - _EPSILON)


def setpoint_limits(average: int, config: Config) -> tuple[int, int]:
    """The lowest and highest set-point room control may send."""
    return max(SETPOINT_MIN, average - config.max_offset), min(SETPOINT_MAX, average + config.max_offset)


def supervise(
    snapshot: Snapshot,
    setpoint: int,
    average: int | None,
    state: SetpointState = SetpointState(),
    config: Config = Config(),
) -> tuple[SetpointRecommendation, SetpointState]:
    """Run one set-point step (#110). `setpoint` is the aircon's current
    set-point and `average` the average room target (see `average_target`).

    Easing off: every room over-served (past its target by more than the
    short threshold: too cool when cooling, too warm when heating) with its
    damper at its minimum moves the set-point up when cooling, down when
    heating. Pushing harder: a room under-served by more than the threshold
    with its damper fully open, and no longer improving, moves it the other
    way.

    Rooms that are off or have a stale sensor are ignored. The caller sets
    `last_move` when it applies a move, which starts the wait for the next.
    """
    now = snapshot.now
    pause = _aircon_pause(snapshot.aircon)
    if pause is not None:
        return SetpointRecommendation(None, pause), replace(state, readings={})
    mode = snapshot.aircon.mode
    rooms = [z for z in snapshot.zones if _zone_pause(z, now, config) is None]
    if not rooms or average is None:
        return SetpointRecommendation(None, Reason.NO_ROOMS), replace(state, readings={})
    state = replace(state, readings={
        z.zone_id: _add_reading(state.readings.get(z.zone_id, ()), z, now) for z in rooms
    })

    margin = config.short_threshold + _EPSILON
    stuck = [
        z for z in rooms
        if z.damper >= 100 and _demand(mode, z) > margin and not _improving(mode, z, state.readings[z.zone_id], now)
    ]
    # A damper the airflow floor holds open counts as at its minimum: the
    # floor, not the room, is why it is open (#75).
    over_served = all(
        _demand(mode, z) < -margin and z.damper <= max(_lowest(config), _floor_need(snapshot, z, config))
        for z in rooms
    )
    easier = 1 if mode is Mode.COOL else -1
    if stuck:
        way, reason, due = -easier, Reason.ROOM_SHORT, any(_wait_over(z, state.last_move, now) for z in stuck)
    elif over_served:
        way, reason, due = easier, Reason.EASING_OFF, all(_wait_over(z, state.last_move, now) for z in rooms)
    else:
        return SetpointRecommendation(None, Reason.HOLDING), state

    lower, upper = setpoint_limits(average, config)
    target = min(upper, max(lower, setpoint + way * config.setpoint_step))
    if (target - setpoint) * way <= 0:
        return SetpointRecommendation(None, Reason.AT_LIMIT), state
    if not due:
        return SetpointRecommendation(None, Reason.HOLDING), state
    return SetpointRecommendation(target, reason), state


def _wait_over(zone: Zone, last_move: float | None, now: float) -> bool:
    """The wait after a set-point move is over, as far as this room's sensor goes."""
    if last_move is None or now - last_move >= SETPOINT_WAIT_MAX:
        return True
    return now - last_move >= SETPOINT_WAIT and zone.reported_at > last_move


def _window_end(zone: Zone, now: float) -> float:
    """When the room's temperature is known up to: its last report, or now
    once the sensor has been silent so long that the room must be steady. A
    sensor that reports once an hour is then judged from reading to reading,
    not on the reading it repeats in between."""
    return zone.reported_at if now - zone.reported_at < SETPOINT_WAIT_MAX else now


def _add_reading(
    readings: tuple[tuple[float, float], ...], zone: Zone, now: float,
) -> tuple[tuple[float, float], ...]:
    """The room's readings with its latest one, less those too old to need.
    The first counts from now, whenever it was reported."""
    if not readings:
        return ((now, zone.temperature),)
    if zone.reported_at > readings[-1][0]:
        readings += ((zone.reported_at, zone.temperature),)
    before = [r for r in readings if r[0] <= _window_end(zone, now) - SETPOINT_WAIT]
    return readings[max(0, len(before) - 1):]


def _improving(mode: Mode, zone: Zone, readings: tuple[tuple[float, float], ...], now: float) -> bool:
    """The room moved at least IMPROVING towards its target over the last
    SETPOINT_WAIT, or hasn't been watched that long."""
    since, temperature = readings[0]
    if since > _window_end(zone, now) - SETPOINT_WAIT:
        return True
    gained = temperature - zone.temperature if mode is Mode.COOL else zone.temperature - temperature
    return gained >= IMPROVING - _EPSILON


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
    others = sum(snapshot.other_dampers) + (snapshot.spill_damper or 0) + sum(
        z.damper for z in snapshot.zones if z.on and z.zone_id != zone.zone_id)
    return ceil((config.airflow_floor - others) / config.step) * config.step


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
