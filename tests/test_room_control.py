"""Issue #20: room temperature drives each zone's damper (pure module).

All zones, temperatures and targets here are made up.

AC1 "warm room in cool / cold room in heat gets more air" -> unit (direct calls)
AC2 "room inside the deadband gets no change" -> unit
AC3 "recommendations are multiples of 5 within [zone minimum, 100]" -> unit (sweep, and with the floor active)
AC4 "second change within the minimum interval is held back" -> unit (fake clock)
AC5 "total of zones that are on is raised to the airflow floor" -> unit
AC6 "pauses give no change with a reason, integrator doesn't wind up" -> unit
AC7 "integrator doesn't grow while the output is saturated" -> unit
AC8 "module imports nothing from homeassistant or airtouch2" -> unit (AST)
AC9 "gate passes" -> the gate itself
Plus a multi-tick scenario: a warm room in cool settles without chattering.
"""
import ast
from dataclasses import replace
from pathlib import Path

import pytest

from custom_components.airtouch2plus import room_control as rc
from custom_components.airtouch2plus.room_control import (
    Aircon,
    Config,
    Mode,
    Reason,
    SetpointState,
    Snapshot,
    Zone,
    supervise,
    tick,
)

CONFIG = Config()
COOL_ON = Aircon(on=True, connected=True, mode=Mode.COOL)
HEAT_ON = Aircon(on=True, connected=True, mode=Mode.HEAT)
PAUSES = {
    Reason.AIRCON_OFF,
    Reason.DISCONNECTED,
    Reason.MODE_NOT_SERVED,
    Reason.ZONE_OFF,
    Reason.SENSOR_STALE,
}


def zone(zone_id=1, *, on=True, damper=50, temperature=24.0, target=22.0, reported_at=None, now=1000.0):
    return Zone(
        zone_id=zone_id,
        on=on,
        damper=damper,
        temperature=temperature,
        reported_at=now if reported_at is None else reported_at,
        target=target,
    )


def snap(*zones, now=1000.0, aircon=COOL_ON, other_dampers=(100,)):
    # other_dampers defaults to one wide-open uncontrolled zone, so the
    # airflow floor stays out of the way unless a test wants it.
    return Snapshot(now=now, aircon=aircon, zones=tuple(zones), other_dampers=tuple(other_dampers))


# AC1


def test_cool_warm_room_gets_more_air():
    recs, _ = tick(snap(zone(damper=50, temperature=24.0, target=22.0)), {}, CONFIG)
    assert recs[1].damper is not None
    assert recs[1].damper > 50


def test_heat_cold_room_gets_more_air():
    recs, _ = tick(
        snap(zone(damper=50, temperature=18.0, target=21.0), aircon=HEAT_ON), {}, CONFIG
    )
    assert recs[1].damper is not None
    assert recs[1].damper > 50


def test_cool_cold_room_gets_less_air():
    recs, _ = tick(snap(zone(damper=80, temperature=20.0, target=22.0)), {}, CONFIG)
    assert recs[1].damper is not None
    assert recs[1].damper < 80


def test_heat_warm_room_gets_less_air():
    recs, _ = tick(
        snap(zone(damper=80, temperature=23.0, target=21.0), aircon=HEAT_ON), {}, CONFIG
    )
    assert recs[1].damper is not None
    assert recs[1].damper < 80


# AC2


@pytest.mark.parametrize("offset", [-0.3, -0.1, 0.0, 0.2, 0.3])
def test_inside_deadband_no_change(offset):
    recs, _ = tick(snap(zone(damper=50, temperature=22.0 + offset, target=22.0)), {}, CONFIG)
    assert recs[1].damper is None
    assert recs[1].reason is Reason.IN_DEADBAND


def test_deadband_does_not_integrate():
    state = {}
    for t in range(0, 36000, 60):
        # The sensor reports every tick, so the zone never pauses.
        z = zone(damper=50, temperature=22.2, target=22.0, now=float(t))
        recs, state = tick(snap(z, now=float(t)), state, CONFIG)
        assert recs[1].reason is Reason.IN_DEADBAND
    # After ten hours inside the deadband, stepping just outside it gives the
    # same answer as a fresh controller would.
    just_out = zone(damper=50, temperature=22.5, target=22.0, now=36000.0)
    carried, _ = tick(snap(just_out, now=36000.0), state, CONFIG)
    fresh, _ = tick(snap(just_out, now=36000.0), {}, CONFIG)
    assert carried[1].damper == fresh[1].damper


# AC3


@pytest.mark.parametrize("mode", [COOL_ON, HEAT_ON])
@pytest.mark.parametrize("damper", [0, 10, 30, 45, 50, 85, 100])
@pytest.mark.parametrize("error", [-6.0, -2.0, -0.7, 0.7, 2.0, 6.0])
def test_recommendation_on_step_and_in_range(mode, damper, error):
    recs, _ = tick(
        snap(zone(damper=damper, temperature=22.0 + error, target=22.0), aircon=mode),
        {},
        CONFIG,
    )
    value = recs[1].damper
    if value is not None:
        assert value % 5 == 0
        assert CONFIG.zone_min <= value <= 100


def test_recommendations_stay_on_step_over_many_ticks():
    state = {}
    damper = 50
    for i, t in enumerate(range(0, 7200, 60)):
        temp = 22.0 + (3.7 if (i // 10) % 2 == 0 else -2.3)
        recs, state = tick(snap(zone(damper=damper, temperature=temp, now=float(t)), now=float(t)), state, CONFIG)
        if recs[1].damper is not None:
            damper = recs[1].damper
            assert damper % 5 == 0
            assert CONFIG.zone_min <= damper <= 100


@pytest.mark.parametrize("damper, other", [(0, 95), (10, 85), (33, 62), (47, 50)])
def test_airflow_floor_raise_stays_on_step_and_in_range(damper, other):
    # Both rooms sit on target, so only the floor moves anything. Zone 1 starts
    # below the zone minimum or off the step grid, and the shortfall is under
    # one step, so the floor raises it once.
    recs, _ = tick(
        snap(
            zone(1, damper=damper, temperature=22.0, target=22.0),
            zone(2, damper=other, temperature=22.0, target=22.0),
            other_dampers=(),
        ),
        {},
        CONFIG,
    )
    assert recs[1].reason is Reason.AIRFLOW_FLOOR
    value = recs[1].damper
    assert value is not None
    assert value % 5 == 0
    assert CONFIG.zone_min <= value <= 100
    assert value + other >= CONFIG.airflow_floor


# AC4


def test_second_change_within_interval_held_then_allowed():
    state = {}
    recs, state = tick(snap(zone(damper=50, temperature=23.0, now=0.0), now=0.0), state, CONFIG)
    first = recs[1].damper
    assert first is not None

    # Room got warmer: the controller would change again, but too soon.
    hotter = 26.0
    t_soon = CONFIG.min_interval - 1
    recs, state = tick(snap(zone(damper=first, temperature=hotter, now=t_soon), now=t_soon), state, CONFIG)
    assert recs[1].damper is None
    assert recs[1].reason is Reason.RATE_LIMITED

    t_later = CONFIG.min_interval
    recs, state = tick(snap(zone(damper=first, temperature=hotter, now=t_later), now=t_later), state, CONFIG)
    assert recs[1].damper is not None
    assert recs[1].damper > first


def test_rate_limit_is_per_zone():
    state = {}
    recs, state = tick(snap(zone(1, damper=50, temperature=23.0, now=0.0), now=0.0), state, CONFIG)
    assert recs[1].damper is not None
    recs, state = tick(
        snap(
            zone(1, damper=recs[1].damper, temperature=26.0, now=60.0),
            zone(2, damper=50, temperature=26.0, now=60.0),
            now=60.0,
        ),
        state,
        CONFIG,
    )
    assert recs[1].reason is Reason.RATE_LIMITED
    assert recs[2].damper is not None


# AC5


def test_airflow_floor_raises_controlled_zones():
    # Two cold rooms in cool would both drop to the minimum; with no other
    # zone on, that's below the floor.
    recs, _ = tick(
        snap(
            zone(1, damper=50, temperature=19.0, target=22.0),
            zone(2, damper=50, temperature=20.0, target=22.0),
            other_dampers=(),
        ),
        {},
        CONFIG,
    )
    total = sum(r.damper if r.damper is not None else 50 for r in recs.values())
    assert total >= CONFIG.airflow_floor
    assert any(r.reason is Reason.AIRFLOW_FLOOR for r in recs.values())


def test_airflow_floor_counts_other_zones_that_are_on():
    recs_alone, _ = tick(
        snap(zone(1, damper=50, temperature=19.0, target=22.0), other_dampers=()),
        {},
        CONFIG,
    )
    recs_helped, _ = tick(
        snap(zone(1, damper=50, temperature=19.0, target=22.0), other_dampers=(60, 40)),
        {},
        CONFIG,
    )
    assert recs_alone[1].damper == 100
    assert recs_helped[1].damper < 100


def test_airflow_floor_raises_most_under_served_first():
    # Zone 2 is the warmest relative to target in cool: it gets raised first.
    recs, _ = tick(
        snap(
            zone(1, damper=30, temperature=21.5, target=22.0),
            zone(2, damper=30, temperature=22.1, target=22.0),
            other_dampers=(30,),
        ),
        {},
        CONFIG,
    )
    d1 = recs[1].damper if recs[1].damper is not None else 30
    d2 = recs[2].damper if recs[2].damper is not None else 30
    assert d1 + d2 + 30 >= CONFIG.airflow_floor
    assert d2 > d1


# AC6


@pytest.mark.parametrize(
    "aircon, reason",
    [
        (Aircon(on=False, connected=True, mode=Mode.COOL), Reason.AIRCON_OFF),
        (Aircon(on=True, connected=False, mode=Mode.COOL), Reason.DISCONNECTED),
        (Aircon(on=True, connected=True, mode=Mode.OTHER), Reason.MODE_NOT_SERVED),
    ],
)
def test_aircon_pauses(aircon, reason):
    recs, _ = tick(snap(zone(damper=50, temperature=26.0), aircon=aircon), {}, CONFIG)
    assert recs[1].damper is None
    assert recs[1].reason is reason


def test_zone_off_pauses():
    recs, _ = tick(snap(zone(on=False, damper=50, temperature=26.0)), {}, CONFIG)
    assert recs[1].damper is None
    assert recs[1].reason is Reason.ZONE_OFF


@pytest.mark.parametrize("reported_at, temperature", [(0.0, 26.0), (None, None)])
def test_stale_sensor_pauses(reported_at, temperature):
    now = CONFIG.stale_after + 1
    z = Zone(zone_id=1, on=True, damper=50, temperature=temperature, reported_at=reported_at, target=22.0)
    recs, _ = tick(snap(z, now=now), {}, CONFIG)
    assert recs[1].damper is None
    assert recs[1].reason is Reason.SENSOR_STALE


# Issue #89: AC1 "zone off with a stale sensor pauses as zone_off" -> unit (locks in existing order)
#            AC2 "reading exactly stale_after old is usable, one second older is stale" -> unit
#            AC3 "gate passes" -> the gate itself


def test_a_zone_that_is_off_with_a_stale_sensor_pauses_as_zone_off():
    now = CONFIG.stale_after + 1
    z = Zone(zone_id=1, on=False, damper=50, temperature=26.0, reported_at=0.0, target=22.0)
    recs, _ = tick(snap(z, now=now), {}, CONFIG)
    assert recs[1].reason is Reason.ZONE_OFF


def test_a_reading_exactly_stale_after_old_is_not_stale():
    now = 10 * 3600.0
    assert not rc.sensor_stale(26.0, now - CONFIG.stale_after, now, CONFIG)


def test_a_reading_one_second_older_than_stale_after_is_stale():
    now = 10 * 3600.0
    assert rc.sensor_stale(26.0, now - CONFIG.stale_after - 1, now, CONFIG)


# Issue #68: AC1 "3 h old, unchanged value is not stale by default" -> unit
#            AC2 "no temperature (unavailable, unknown, not a number) is stale" -> unit
#            AC3 "silent for over 6 h is stale by default" -> unit


def test_a_sensor_silent_for_three_hours_is_not_stale_by_default():
    now = 10 * 3600.0
    z = zone(temperature=26.0, reported_at=now - 3 * 3600, now=now)
    recs, _ = tick(snap(z, now=now), {}, CONFIG)
    assert recs[1].reason is not Reason.SENSOR_STALE


def test_a_sensor_silent_for_seven_hours_is_stale_by_default():
    now = 10 * 3600.0
    z = zone(temperature=26.0, reported_at=now - 7 * 3600, now=now)
    recs, _ = tick(snap(z, now=now), {}, CONFIG)
    assert recs[1].reason is Reason.SENSOR_STALE


def test_the_default_stale_age_is_six_hours():
    # CONFIG is Config(): the boundary is pinned either side of 6 h.
    now = 10 * 3600.0
    just_under = zone(temperature=26.0, reported_at=now - (6 * 3600 - 60), now=now)
    just_over = zone(temperature=26.0, reported_at=now - (6 * 3600 + 60), now=now)
    recs_under, _ = tick(snap(just_under, now=now), {}, CONFIG)
    recs_over, _ = tick(snap(just_over, now=now), {}, CONFIG)
    assert recs_under[1].reason is not Reason.SENSOR_STALE
    assert recs_over[1].reason is Reason.SENSOR_STALE


def test_a_zone_with_no_temperature_is_stale_however_fresh_the_report():
    z = Zone(zone_id=1, on=True, damper=50, temperature=None, reported_at=1000.0, target=22.0)
    recs, _ = tick(snap(z, now=1000.0), {}, CONFIG)
    assert recs[1].reason is Reason.SENSOR_STALE


@pytest.mark.parametrize("pause", ["aircon_off", "disconnected", "mode_other", "zone_off", "stale"])
def test_pause_resets_integrator(pause):
    state = {}
    t = 0.0
    # Build up integral on a warm room.
    for _ in range(20):
        recs, state = tick(snap(zone(damper=50, temperature=23.0, now=t), now=t), state, CONFIG)
        t += 60
    # Long pause, room still warm.
    for _ in range(100):
        aircon = {
            "aircon_off": Aircon(on=False, connected=True, mode=Mode.COOL),
            "disconnected": Aircon(on=True, connected=False, mode=Mode.COOL),
            "mode_other": Aircon(on=True, connected=True, mode=Mode.OTHER),
        }.get(pause, COOL_ON)
        z = zone(
            on=pause != "zone_off",
            damper=50,
            temperature=23.0,
            reported_at=t - CONFIG.stale_after - 1 if pause == "stale" else None,
            now=t,
        )
        recs, state = tick(snap(z, now=t, aircon=aircon), state, CONFIG)
        assert recs[1].damper is None
        t += 60
    # Resumed: same answer as a fresh controller.
    resumed = snap(zone(damper=50, temperature=23.0, now=t), now=t)
    carried, _ = tick(resumed, state, CONFIG)
    fresh, _ = tick(resumed, {}, CONFIG)
    assert carried[1].damper == fresh[1].damper


def test_recommendation_carries_only_a_damper_setting():
    # The module only ever recommends damper settings.
    assert set(rc.Recommendation.__dataclass_fields__) == {"zone_id", "damper", "reason"}


# AC7


def test_integrator_does_not_grow_at_full_open():
    state = {}
    z_hot = dict(damper=100, temperature=27.0, target=22.0)
    t = 0.0
    recs, state = tick(snap(zone(**z_hot, now=t), now=t), state, CONFIG)
    held = state[1].integral
    for _ in range(200):
        t += 60
        recs, state = tick(snap(zone(**z_hot, now=t), now=t), state, CONFIG)
    assert state[1].integral <= held
    # Room overshoots below target: the damper comes off 100 straight away.
    t += CONFIG.min_interval
    recs, state = tick(snap(zone(damper=100, temperature=21.0, target=22.0, now=t), now=t), state, CONFIG)
    assert recs[1].damper is not None
    assert recs[1].damper < 100


def test_integrator_does_not_shrink_at_zone_minimum():
    state = {}
    z_cold = dict(damper=CONFIG.zone_min, temperature=18.0, target=22.0)
    t = 0.0
    recs, state = tick(snap(zone(**z_cold, now=t), now=t, other_dampers=(100, 100)), state, CONFIG)
    held = state[1].integral
    for _ in range(200):
        t += 60
        recs, state = tick(snap(zone(**z_cold, now=t), now=t, other_dampers=(100, 100)), state, CONFIG)
    assert state[1].integral >= held
    t += CONFIG.min_interval
    recs, state = tick(
        snap(zone(damper=CONFIG.zone_min, temperature=23.0, target=22.0, now=t), now=t, other_dampers=(100, 100)),
        state,
        CONFIG,
    )
    assert recs[1].damper is not None
    assert recs[1].damper > CONFIG.zone_min


# AC8


def test_module_imports_no_home_assistant_or_library():
    source = Path(rc.__file__).read_text(encoding="utf-8")
    for node in ast.walk(ast.parse(source)):
        names = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [node.module or ""]
            assert node.level == 0, "relative import pulls in the package"
        for name in names:
            root = name.split(".")[0]
            assert root not in {"homeassistant", "airtouch2"}, name


# Multi-tick scenario


def test_warm_room_in_cool_converges_without_chattering():
    """A simple room model: supply air cools it in proportion to the damper,
    the outside warms it. Ticks every minute for eight hours."""
    supply, outside = 14.0, 30.0
    cool_rate, leak_rate = 0.0004, 0.0003  # per second
    target = 23.0
    temp, damper = 27.0, 40
    state = {}
    changes = []
    temps = []
    dt = 60.0
    for i in range(8 * 60):
        now = i * dt
        recs, state = tick(
            snap(zone(damper=damper, temperature=round(temp, 1), target=target, now=now), now=now),
            state,
            CONFIG,
        )
        if recs[1].damper is not None:
            changes.append((now, recs[1].damper))
            damper = recs[1].damper
        d = damper / 100
        temp += dt * (cool_rate * d * (supply - temp) + leak_rate * (outside - temp))
        temps.append(temp)

    last_two_hours = temps[-120:]
    assert all(abs(t - target) <= 0.5 for t in last_two_hours)
    late_changes = [c for c in changes if c[0] >= 4 * 3600]
    assert len(late_changes) <= 2
    assert len(changes) <= 20


# Issue #21: set-point supervisor. Rooms, temperatures and set-points are made up.
#
# S1 "short room at 100% for the short time: one step towards demand" -> unit (fake clock)
# S2 "short for less than the short time: no change" -> unit
# S3 "all satisfied and dampers near minimum: step back, stop at baseline" -> unit
# S4 "never outside baseline +/- max offset or 10-35, whole degrees" -> unit (long run)
# S5 "pauses: no change with a reason, timers restart" -> unit
# S6 "stale and off rooms are ignored" -> unit
# S7 "after a move wait the short time before the next" -> unit
# S8 "gate passes" -> the gate itself

SHORT_TIME = CONFIG.short_time
SATISFIED_TIME = CONFIG.satisfied_time
LOW = rc._lowest(CONFIG)


def supervise_for(zones_at, *, seconds, setpoint, baseline, aircon=COOL_ON, state=None, start=0.0,
                  apply=False, interval=60.0, config=CONFIG, other_dampers=(100,)):
    """Tick the supervisor every `interval` seconds. `zones_at(now)` gives the zones.
    With `apply`, a recommended set-point becomes the next tick's set-point.
    Returns (list of (now, recommendation), final state, final set-point)."""
    state = SetpointState() if state is None else state
    out = []
    n = int(seconds // interval)
    for i in range(n + 1):
        now = start + i * interval
        snapshot = Snapshot(now=now, aircon=aircon, zones=tuple(zones_at(now)), other_dampers=other_dampers)
        rec, state = supervise(snapshot, setpoint, baseline, state, config)
        out.append((now, rec))
        if apply and rec.setpoint is not None:
            setpoint = rec.setpoint
    return out, state, setpoint


def short_cool(now, zone_id=1):
    return zone(zone_id, damper=100, temperature=24.5, target=22.0, now=now)


def short_heat(now, zone_id=1):
    return zone(zone_id, damper=100, temperature=18.5, target=21.0, now=now)


def happy_cool(now, zone_id=1):
    """Cool mode, 0.6 °C below its target: clear of the short threshold the
    comfortable way (#76), with its damper at the lowest setting."""
    return zone(zone_id, damper=LOW, temperature=21.4, target=22.0, now=now)


def moves(out):
    return [(now, rec.setpoint) for now, rec in out if rec.setpoint is not None]


# S1


def test_cool_short_room_steps_set_point_down():
    out, _, _ = supervise_for(lambda n: [short_cool(n)], seconds=SHORT_TIME, setpoint=24, baseline=24)
    assert moves(out) == [(SHORT_TIME, 23)]
    assert out[-1][1].reason is Reason.ROOM_SHORT


def test_heat_short_room_steps_set_point_up():
    out, _, _ = supervise_for(
        lambda n: [short_heat(n)], seconds=SHORT_TIME, setpoint=21, baseline=21, aircon=HEAT_ON
    )
    assert moves(out) == [(SHORT_TIME, 22)]


def test_short_needs_damper_fully_open():
    def zones(n):
        return [zone(damper=95, temperature=24.5, target=22.0, now=n)]

    out, _, _ = supervise_for(zones, seconds=SHORT_TIME * 3, setpoint=24, baseline=24)
    assert moves(out) == []


def test_short_threshold_is_exclusive():
    def zones(n):
        # exactly the threshold over
        return [zone(damper=100, temperature=22.0 + CONFIG.short_threshold, target=22.0, now=n)]

    out, _, _ = supervise_for(zones, seconds=SHORT_TIME * 3, setpoint=24, baseline=24)
    assert moves(out) == []


def test_room_short_the_comfortable_way_is_not_short():
    # Cool, room colder than target at a fully open damper: not short.
    def zones(n):
        return [zone(damper=100, temperature=20.0, target=22.0, now=n)]

    out, _, _ = supervise_for(zones, seconds=SHORT_TIME * 3, setpoint=24, baseline=24)
    assert moves(out) == []


def test_any_one_short_room_is_enough():
    def zones(n):
        return [happy_cool(n, 1), short_cool(n, 2)]

    out, _, _ = supervise_for(zones, seconds=SHORT_TIME, setpoint=24, baseline=24)
    assert moves(out) == [(SHORT_TIME, 23)]


# S2


def test_short_for_less_than_short_time_gives_no_change():
    out, _, _ = supervise_for(
        lambda n: [short_cool(n)], seconds=SHORT_TIME - 60, setpoint=24, baseline=24
    )
    assert moves(out) == []


def test_short_timer_restarts_when_room_recovers():
    recover_at = SHORT_TIME - 240

    def zones(n):
        # Short for most of the short time, fine for one tick, short again.
        recovered = recover_at <= n < recover_at + 60
        return [happy_cool(n) if recovered else short_cool(n)]

    out, _, _ = supervise_for(zones, seconds=recover_at + 60 + SHORT_TIME - 120, setpoint=24, baseline=24)
    assert moves(out) == []


def test_short_timer_is_per_room():
    # Two rooms take turns being short; neither is short for the short time.
    def zones(n):
        first_turn = int(n // 600) % 2 == 0
        return [short_cool(n, 1) if first_turn else happy_cool(n, 1),
                happy_cool(n, 2) if first_turn else short_cool(n, 2)]

    out, _, _ = supervise_for(zones, seconds=SHORT_TIME * 3, setpoint=24, baseline=24)
    assert moves(out) == []


# S3


def test_all_satisfied_steps_back_towards_baseline_and_stops():
    out, _, final = supervise_for(
        lambda n: [happy_cool(n)], seconds=SATISFIED_TIME * 6, setpoint=22, baseline=24, apply=True
    )
    assert moves(out) == [(SATISFIED_TIME, 23), (SATISFIED_TIME * 2, 24)]
    assert final == 24
    assert out[-1][1].reason is Reason.AT_BASELINE


@pytest.mark.parametrize("setpoint, expected", [(23, 22), (21, 22)])
def test_step_back_never_overshoots_baseline_with_a_bigger_step(setpoint, expected):
    # A two-degree step with a one-degree gap: land on baseline, not past it.
    wide = replace(CONFIG, setpoint_step=2)
    out, _, _ = supervise_for(
        lambda n: [happy_cool(n)], seconds=SATISFIED_TIME, setpoint=setpoint, baseline=22, config=wide
    )
    assert moves(out) == [(SATISFIED_TIME, expected)]


def test_all_satisfied_steps_back_down_in_heat_too():
    def zones(n):
        return [zone(damper=LOW, temperature=21.6, target=21.0, now=n)]

    out, _, final = supervise_for(
        zones, seconds=SATISFIED_TIME * 6, setpoint=23, baseline=21, aircon=HEAT_ON, apply=True
    )
    assert final == 21
    assert [s for _, s in moves(out)] == [22, 21]


def test_past_target_the_comfortable_way_counts_as_satisfied():
    def zones(n):
        return [zone(damper=LOW, temperature=20.0, target=22.0, now=n)]  # cool, room cold

    out, _, _ = supervise_for(zones, seconds=SATISFIED_TIME, setpoint=22, baseline=24)
    assert moves(out) == [(SATISFIED_TIME, 23)]
    assert out[-1][1].reason is Reason.SATISFIED


def test_satisfied_timer_restarts_when_a_room_leaves_satisfied():
    def zones(n):
        # Satisfied for 19 minutes, one tick out of band, then satisfied again.
        out_of_band = n == SATISFIED_TIME
        return [zone(damper=LOW, temperature=25.0, target=22.0, now=n)] if out_of_band else [happy_cool(n)]

    out, _, _ = supervise_for(zones, seconds=SATISFIED_TIME * 2 + 60, setpoint=22, baseline=24)
    assert moves(out) == [(SATISFIED_TIME + 60 + SATISFIED_TIME, 23)]


def test_damper_just_above_minimum_still_counts_as_near():
    def zones(n):
        return [zone(damper=LOW + CONFIG.step, temperature=21.4, target=22.0, now=n)]

    out, _, _ = supervise_for(zones, seconds=SATISFIED_TIME, setpoint=22, baseline=24)
    assert moves(out) == [(SATISFIED_TIME, 23)]


def test_one_damper_well_above_minimum_blocks_step_back():
    def zones(n):
        return [happy_cool(n, 1), zone(2, damper=60, temperature=21.4, target=22.0, now=n)]

    out, _, _ = supervise_for(zones, seconds=SATISFIED_TIME * 3, setpoint=22, baseline=24)
    assert moves(out) == []


def test_one_room_outside_deadband_blocks_step_back():
    def zones(n):
        return [happy_cool(n, 1), zone(2, damper=LOW, temperature=22.6, target=22.0, now=n)]

    out, _, _ = supervise_for(zones, seconds=SATISFIED_TIME * 3, setpoint=22, baseline=24)
    assert moves(out) == []


def test_satisfied_for_less_than_satisfied_time_gives_no_change():
    out, _, _ = supervise_for(
        lambda n: [happy_cool(n)], seconds=SATISFIED_TIME - 60, setpoint=22, baseline=24
    )
    assert moves(out) == []


def test_set_point_at_baseline_with_all_satisfied_holds():
    out, _, _ = supervise_for(
        lambda n: [happy_cool(n)], seconds=SATISFIED_TIME * 3, setpoint=24, baseline=24
    )
    assert moves(out) == []
    assert out[-1][1].reason is Reason.AT_BASELINE


# S4


@pytest.mark.parametrize("aircon,maker,baseline", [(COOL_ON, short_cool, 24), (HEAT_ON, short_heat, 21)])
def test_set_point_never_leaves_max_offset(aircon, maker, baseline):
    out, _, final = supervise_for(
        lambda n: [maker(n)], seconds=SHORT_TIME * 20, setpoint=baseline, baseline=baseline,
        aircon=aircon, apply=True,
    )
    assert abs(final - baseline) == CONFIG.max_offset
    assert out[-1][1].reason is Reason.AT_LIMIT
    assert out[-1][1].setpoint is None


def test_set_point_never_leaves_aircon_range_low():
    out, _, final = supervise_for(
        lambda n: [short_cool(n)], seconds=SHORT_TIME * 20, setpoint=11, baseline=11, apply=True
    )
    assert final == 10  # baseline - 3 would be 8


def test_set_point_never_leaves_aircon_range_high():
    out, _, final = supervise_for(
        lambda n: [short_heat(n)], seconds=SHORT_TIME * 20, setpoint=34, baseline=34,
        aircon=HEAT_ON, apply=True,
    )
    assert final == 35  # baseline + 3 would be 37


def test_every_recommendation_is_a_whole_degree_within_bounds():
    def zones(n):
        # Alternate between a long short spell and a long satisfied spell.
        return [short_cool(n)] if int(n // 14400) % 2 == 0 else [happy_cool(n)]

    out, _, _ = supervise_for(zones, seconds=14400 * 6, setpoint=24, baseline=24, apply=True)
    seen = [rec.setpoint for _, rec in out if rec.setpoint is not None]
    assert seen
    for s in seen:
        assert isinstance(s, int)
        assert 24 - CONFIG.max_offset <= s <= 24 + CONFIG.max_offset


def test_set_point_outside_the_band_is_never_pushed_further_out():
    # Baseline moved: the aircon sits 5 above the new baseline's limit.
    out, _, _ = supervise_for(
        lambda n: [short_heat(n)], seconds=SHORT_TIME * 2, setpoint=30, baseline=21,
        aircon=HEAT_ON,
    )
    assert all(rec.setpoint is None or rec.setpoint <= 30 for _, rec in out)
    assert out[-1][1].reason is Reason.AT_LIMIT


# S5


@pytest.mark.parametrize(
    "aircon,reason",
    [
        (Aircon(on=False, connected=True, mode=Mode.COOL), Reason.AIRCON_OFF),
        (Aircon(on=True, connected=False, mode=Mode.COOL), Reason.DISCONNECTED),
        (Aircon(on=True, connected=True, mode=Mode.OTHER), Reason.MODE_NOT_SERVED),
    ],
)
def test_pauses_give_no_change_with_a_reason(aircon, reason):
    out, _, _ = supervise_for(
        lambda n: [short_cool(n)], seconds=SHORT_TIME * 3, setpoint=24, baseline=24, aircon=aircon
    )
    assert moves(out) == []
    assert {rec.reason for _, rec in out} == {reason}


def test_pause_restarts_the_short_timer():
    first, state, _ = supervise_for(
        lambda n: [short_cool(n)], seconds=SHORT_TIME - 60, setpoint=24, baseline=24
    )
    off = Aircon(on=False, connected=True, mode=Mode.COOL)
    _, state, _ = supervise_for(
        lambda n: [short_cool(n)], seconds=0, setpoint=24, baseline=24, aircon=off,
        state=state, start=SHORT_TIME,
    )
    out, _, _ = supervise_for(
        lambda n: [short_cool(n)], seconds=SHORT_TIME - 60, setpoint=24, baseline=24,
        state=state, start=SHORT_TIME + 60,
    )
    assert moves(out) == []  # without the reset this would have moved already
    out, _, _ = supervise_for(
        lambda n: [short_cool(n)], seconds=SHORT_TIME, setpoint=24, baseline=24,
        state=state, start=SHORT_TIME + 60,
    )
    assert moves(out) == [(SHORT_TIME + 60 + SHORT_TIME, 23)]


def test_pause_restarts_the_satisfied_timer():
    _, state, _ = supervise_for(
        lambda n: [happy_cool(n)], seconds=SATISFIED_TIME - 60, setpoint=22, baseline=24
    )
    off = Aircon(on=False, connected=True, mode=Mode.COOL)
    _, state, _ = supervise_for(
        lambda n: [happy_cool(n)], seconds=0, setpoint=22, baseline=24, aircon=off,
        state=state, start=SATISFIED_TIME,
    )
    out, _, _ = supervise_for(
        lambda n: [happy_cool(n)], seconds=SATISFIED_TIME, setpoint=22, baseline=24,
        state=state, start=SATISFIED_TIME + 60,
    )
    assert moves(out) == [(SATISFIED_TIME + 60 + SATISFIED_TIME, 23)]


# S6


def test_stale_sensor_room_is_ignored_for_short():
    def zones(n):
        return [zone(damper=100, temperature=24.5, target=22.0, reported_at=n - CONFIG.stale_after - 1, now=n)]

    out, _, _ = supervise_for(zones, seconds=SHORT_TIME * 3, setpoint=24, baseline=24)
    assert moves(out) == []


def test_stale_sensor_room_does_not_block_satisfied():
    def zones(n):
        stale = zone(2, damper=100, temperature=26.0, target=22.0, reported_at=n - CONFIG.stale_after - 1, now=n)
        return [happy_cool(n, 1), stale]

    out, _, _ = supervise_for(zones, seconds=SATISFIED_TIME, setpoint=22, baseline=24)
    assert moves(out) == [(SATISFIED_TIME, 23)]


def test_missing_temperature_is_ignored():
    def zones(n):
        return [Zone(zone_id=1, on=True, damper=100, temperature=None, reported_at=None, target=22.0)]

    out, _, _ = supervise_for(zones, seconds=SHORT_TIME * 3, setpoint=24, baseline=24)
    assert moves(out) == []


def test_zone_that_is_off_is_ignored():
    def zones(n):
        return [zone(1, on=False, damper=100, temperature=26.0, target=22.0, now=n), happy_cool(n, 2)]

    out, _, _ = supervise_for(zones, seconds=SATISFIED_TIME, setpoint=22, baseline=24)
    assert moves(out) == [(SATISFIED_TIME, 23)]


def test_no_usable_rooms_means_no_change_and_no_step_back():
    def zones(n):
        return [zone(damper=LOW, temperature=22.0, target=22.0, reported_at=n - CONFIG.stale_after - 1, now=n)]

    out, _, _ = supervise_for(zones, seconds=SATISFIED_TIME * 3, setpoint=22, baseline=24)
    assert moves(out) == []
    assert out[-1][1].reason is Reason.NO_ROOMS


@pytest.mark.parametrize(
    "maker, setpoint, spell",
    [(happy_cool, 22, SATISFIED_TIME), (short_cool, 24, SHORT_TIME)],
)
def test_no_usable_rooms_clears_the_timers(maker, setpoint, spell):
    def zones(n):
        gap = n == spell  # one tick with no usable room
        if gap:
            return [zone(damper=LOW, temperature=22.0, target=22.0, reported_at=n - CONFIG.stale_after - 1, now=n)]
        return [maker(n)]

    out, _, _ = supervise_for(zones, seconds=spell * 2 + 60, setpoint=setpoint, baseline=24)
    assert out[int(spell // 60)][1].reason is Reason.NO_ROOMS
    assert moves(out) == [(spell + 60 + spell, setpoint + (1 if maker is happy_cool else -1))]


# S7


def test_after_a_move_wait_the_short_time_before_the_next():
    out, _, final = supervise_for(
        lambda n: [short_cool(n)], seconds=SHORT_TIME * 3, setpoint=24, baseline=24, apply=True
    )
    assert moves(out) == [(SHORT_TIME, 23), (SHORT_TIME * 2, 22), (SHORT_TIME * 3, 21)]
    assert final == 21


def test_unechoed_move_does_not_repeat_early():
    # The aircon never echoes: the supervisor keeps being told 24.
    out, _, _ = supervise_for(
        lambda n: [short_cool(n)], seconds=SHORT_TIME * 2 - 60, setpoint=24, baseline=24
    )
    assert moves(out) == [(SHORT_TIME, 23)]


def test_a_move_can_leave_the_timers_running():
    # A caller that only shows the move (advisory) keeps the timers running.
    state = SetpointState(short_since={1: 0.0})
    snapshot = snap(short_cool(SHORT_TIME), happy_cool(SHORT_TIME, 2), now=SHORT_TIME)

    rec, after = supervise(snapshot, 24, 24, state, CONFIG, restart_timers=False)

    assert rec.setpoint == 23
    assert after == SetpointState(short_since={1: 0.0})


def test_a_step_back_can_leave_the_timers_running():
    # Issue #40: the same hold for the step back towards the baseline.
    state = SetpointState(satisfied_since=0.0)
    snapshot = snap(happy_cool(SATISFIED_TIME), now=SATISFIED_TIME)

    rec, after = supervise(snapshot, 23, 24, state, CONFIG, restart_timers=False)

    assert (rec.setpoint, rec.reason) == (24, Reason.SATISFIED)
    # Every room cold at the lowest setting, short of the baseline: the
    # relaxed move back's wait (#100) starts here, untouched by the move.
    assert after.relaxed_since == SATISFIED_TIME
    assert replace(after, relaxed_since=None, relaxed_from={}) == SetpointState(satisfied_since=0.0)


def test_step_back_waits_the_satisfied_time_after_a_move():
    out, _, _ = supervise_for(
        lambda n: [happy_cool(n)], seconds=SATISFIED_TIME * 2 - 60, setpoint=21, baseline=24,
        apply=True,
    )
    assert moves(out) == [(SATISFIED_TIME, 22)]


# Scenario: a short spell, then recovery, ends back at baseline.


def test_short_spell_then_recovery_returns_to_baseline():
    def zones(n):
        return [short_cool(n)] if n < SHORT_TIME * 2 + 60 else [happy_cool(n)]

    out, _, final = supervise_for(
        zones, seconds=SHORT_TIME * 2 + SATISFIED_TIME * 6, setpoint=24, baseline=24, apply=True
    )
    assert min(s for _, s in moves(out)) == 22
    assert final == 24


# Issue #75: the airflow floor with only controlled zones open.
#
# F1 "satisfied rooms, the floor holding one damper up: the set-point moves back" -> unit (supervise)
# F2 "a damper higher than the floor needs, or one the floor doesn't need, still blocks the move back" -> unit
#    (locks in the move-back rule around F1; passes before the fix)
# F3 "demands that change slightly tick to tick: the floor keeps raising the same zone" -> unit (tick, an hour)
# F4 "a zone the floor no longer holds up loses its place: the next raise goes by demand" -> unit (tick)
# F5 "a damper counts only as far as the floor needs it, given the other zones' real dampers" -> unit (supervise;
#    also zones that are off don't count, and the need sits exactly on the step the floor raises to)
# F6 "a pause keeps the floor's zone" -> unit (tick)
# The simulated house with only controlled zones open: test_room_control_closed_loop.py.


def cold(zone_id, damper, now, temperature=20.0):
    """Cool mode, well below its target: satisfied, and its controller wants the lowest damper."""
    return zone(zone_id, damper=damper, temperature=temperature, target=22.0, now=now)


@pytest.mark.parametrize(
    "dampers",
    [
        (LOW, LOW, LOW + 2 * CONFIG.step),  # 30 + 30 + 40 = 100: the floor holds zone 3 at 40
        (LOW, 70),  # two zones: the floor holds zone 2 at 70
    ],
)
def test_a_damper_the_floor_holds_up_counts_as_near_minimum(dampers):
    def zones(n):
        return [cold(zone_id, damper, n) for zone_id, damper in enumerate(dampers, 1)]

    out, _, _ = supervise_for(zones, seconds=SATISFIED_TIME, setpoint=22, baseline=24, other_dampers=())
    assert moves(out) == [(SATISFIED_TIME, 23)]
    assert out[-1][1].reason is Reason.SATISFIED


@pytest.mark.parametrize(
    "stale_damper, expected",
    [
        (LOW, [(SATISFIED_TIME, 23)]),  # 30 + 30 + 40 = 100: the floor needs zone 3 at 40
        (100, []),  # 100 + 30 + 40: the floor needs nothing, so zone 3 at 40 blocks
    ],
)
def test_a_zone_that_is_on_but_paused_counts_towards_the_floor_hold(stale_damper, expected):
    # Zone 1's sensor is stale: it isn't a room here, but its damper is on and
    # counts towards the floor, as it does when the floor raises a zone.
    def zones(n):
        stale = zone(1, damper=stale_damper, temperature=22.0, target=22.0,
                     reported_at=n - CONFIG.stale_after - 1, now=n)
        return [stale, cold(2, LOW, n), cold(3, LOW + 2 * CONFIG.step, n)]

    out, _, _ = supervise_for(zones, seconds=SATISFIED_TIME * 3, setpoint=22, baseline=24, other_dampers=())
    assert moves(out)[:1] == expected


@pytest.mark.parametrize(
    "dampers, other_dampers",
    [
        ((LOW, LOW, 60), ()),  # the floor needs zone 3 at 40, not 60
        ((LOW, LOW, LOW + 3 * CONFIG.step), ()),  # 45: one step past what the floor needs
        ((LOW, LOW, LOW + 2 * CONFIG.step), (50,)),  # another zone is open: the floor needs nothing
    ],
)
def test_a_damper_the_floor_does_not_need_still_blocks_the_move_back(dampers, other_dampers):
    def zones(n):
        return [cold(zone_id, damper, n) for zone_id, damper in enumerate(dampers, 1)]

    out, _, _ = supervise_for(
        zones, seconds=SATISFIED_TIME * 3, setpoint=22, baseline=24, other_dampers=other_dampers)
    assert moves(out) == []


@pytest.mark.parametrize(
    "dampers",
    [
        (70, 70),  # 140: the floor holds neither up
        (40, 40, 40),  # 120: the floor holds none up
    ],
)
def test_a_damper_the_floor_does_not_hold_up_blocks_the_move_back(dampers):
    # Every room clear below its target (#76). No other zone is open, but the
    # rooms' own dampers already meet the floor: each needs its damper for
    # itself, so the set-point stays.
    def zones(n):
        return [zone(zone_id, damper=damper, temperature=21.4, target=22.0, now=n)
                for zone_id, damper in enumerate(dampers, 1)]

    out, _, _ = supervise_for(zones, seconds=SATISFIED_TIME * 3, setpoint=22, baseline=24, other_dampers=())
    assert moves(out) == []


def test_the_floor_hold_counts_a_damper_below_the_lowest_setting():
    # 20 + 30 + 50 = 100: zone 1 sits below the lowest setting, so the floor
    # really holds zone 3 at 50.
    def zones(n):
        return [cold(1, 20, n), cold(2, LOW, n), cold(3, 50, n)]

    out, _, _ = supervise_for(zones, seconds=SATISFIED_TIME, setpoint=22, baseline=24, other_dampers=())
    assert moves(out) == [(SATISFIED_TIME, 23)]


def test_a_controlled_zone_that_is_off_does_not_count_towards_the_floor_need():
    # 30 + 30 + 40 = 100: the floor holds zone 3 at 40. Zone 4 is off, so its
    # reported damper of 100 gives no air and doesn't count.
    def zones(n):
        return [cold(1, LOW, n), cold(2, LOW, n), cold(3, LOW + 2 * CONFIG.step, n),
                zone(4, on=False, damper=100, temperature=22.0, target=22.0, now=n)]

    out, _, _ = supervise_for(zones, seconds=SATISFIED_TIME, setpoint=22, baseline=24, other_dampers=())
    assert moves(out) == [(SATISFIED_TIME, 23)]


def test_the_floor_need_rounds_up_to_the_step():
    # 100 - 30 - 33 = 37, rounded up to 40: the floor's own raise from 30
    # lands on 40, so zone 2 at 40 is what the floor needs.
    def zones(n):
        return [cold(1, LOW, n), cold(2, LOW + 2 * CONFIG.step, n)]

    out, _, _ = supervise_for(zones, seconds=SATISFIED_TIME, setpoint=22, baseline=24, other_dampers=(33,))
    assert moves(out) == [(SATISFIED_TIME, 23)]


def run_floor(minutes, temperatures, other_dampers=lambda i: (), dampers=None, stale=lambda i: ()):
    """Tick three zones once a minute, applying each recommendation.
    `temperatures(i)` gives the zones' temperatures at minute i; zones in
    `stale(i)` have a stale sensor. Returns the dampers at each minute and the
    minutes each zone got a change."""
    dampers = dict(dampers or {1: LOW, 2: LOW, 3: LOW})
    state = {}
    history, changes = [], {zone_id: [] for zone_id in dampers}
    for i in range(minutes):
        now = i * 60.0
        temps = temperatures(i)
        zones = [cold(zone_id, dampers[zone_id], now, temps[zone_id]) for zone_id in dampers]
        zones = [replace(z, reported_at=now - CONFIG.stale_after - 1) if z.zone_id in stale(i) else z
                 for z in zones]
        recs, state = tick(snap(*zones, now=now, other_dampers=other_dampers(i)), state, CONFIG)
        for zone_id, rec in recs.items():
            if rec.damper is not None:
                dampers[zone_id] = rec.damper
                changes[zone_id].append(i)
        assert sum(dampers.values()) + sum(other_dampers(i)) >= CONFIG.airflow_floor
        history.append(dict(dampers))
    return history, changes


def wobbling(i):
    """Zones 1 and 2 take turns being the slightly warmer one, every minute."""
    wobble = 0.05 if i % 2 else 0.0
    return {1: 20.0 + wobble, 2: 20.05 - wobble, 3: 19.5}


def test_the_airflow_floor_keeps_raising_the_same_zone():
    history, changes = run_floor(60, wobbling)

    raised = [{z for z, d in dampers.items() if d > LOW} for dampers in history]
    assert all(len(r) == 1 for r in raised)
    assert all(r == raised[0] for r in raised), "the floor moved to another zone"
    # One raise at the first tick, then nothing: well inside the rate limit.
    assert sum(len(c) for c in changes.values()) == 1


def test_a_zone_the_floor_no_longer_holds_up_loses_its_place():
    """Zone 2 is warmer, so the floor raises it. Another zone opens and the
    floor isn't needed: zone 2 closes to the lowest. When the other zone
    closes, zone 1 is warmer: the floor raises zone 1, not zone 2."""
    def temperatures(i):
        return {1: 20.0, 2: 20.5, 3: 19.5} if i < 30 else {1: 20.5, 2: 20.0, 3: 19.5}

    def other_dampers(i):
        return (100,) if 10 <= i < 30 else ()

    history, _ = run_floor(40, temperatures, other_dampers)

    assert history[5] == {1: LOW, 2: 40, 3: LOW}
    assert history[29] == {1: LOW, 2: LOW, 3: LOW}
    assert history[-1] == {1: 40, 2: LOW, 3: LOW}


def test_a_pause_keeps_the_floor_on_the_same_zone():
    """The floor holds zone 2 up. Its sensor goes stale for ten minutes, and
    meanwhile zone 1 becomes the warmer room. When zone 2's sensor comes back
    the floor still holds zone 2 up, not zone 1."""
    def temperatures(i):
        return {1: 20.0, 2: 20.5, 3: 19.5} if i < 10 else {1: 20.5, 2: 20.0, 3: 19.5}

    def stale(i):
        return (2,) if 10 <= i < 20 else ()

    history, _ = run_floor(30, temperatures, stale=stale)

    assert history[5] == {1: LOW, 2: 40, 3: LOW}
    assert history[-1] == {1: LOW, 2: 40, 3: LOW}


# Issue #76: move the set-point back only with a clear margin.
#
# M1 "move back only when every room is further below its target than the short threshold (cooling)" -> unit
#    (a room in the deadband, at target, or below it but within the threshold holds the set-point)
# M2 "a room exactly at the margin doesn't count" -> unit (exact, and with floating-point noise)
# M3 "heat mirrors cool" -> unit
# M4 "the damper near the lowest setting still counts, with #75's floor need" -> the S3 and #75 tests above,
#    their rooms now clear of the margin
# The simulated house (set-point settles, comfort band): test_room_control_closed_loop.py.


@pytest.mark.parametrize("temperature", [22.3, 22.0, 21.7, 21.6])
def test_a_room_within_the_short_threshold_of_its_target_holds_the_set_point(temperature):
    # Cool, target 22: in the deadband, at target, and below the deadband but
    # within the short threshold. Room 1 is clear, and both dampers are at the lowest.
    def zones(n):
        return [happy_cool(n, 1), zone(2, damper=LOW, temperature=temperature, target=22.0, now=n)]

    out, _, _ = supervise_for(zones, seconds=SATISFIED_TIME * 3, setpoint=22, baseline=24)
    assert moves(out) == []
    assert out[-1][1].reason is Reason.HOLDING


@pytest.mark.parametrize(
    "temperature, target",
    [
        (21.5, 22.0),  # exactly 0.5 below
        (15.6, 16.1),  # 0.5 below, though the subtraction gives a hair over 0.5
    ],
)
def test_a_room_exactly_at_the_margin_holds_the_set_point(temperature, target):
    def zones(n):
        return [zone(damper=LOW, temperature=temperature, target=target, now=n)]

    out, _, _ = supervise_for(zones, seconds=SATISFIED_TIME * 3, setpoint=22, baseline=24)
    assert moves(out) == []


@pytest.mark.parametrize("temperature", [21.0, 21.4, 21.5])
def test_heat_holds_the_set_point_until_every_room_is_clear_above_its_target(temperature):
    # Heat, target 21: at target, within the threshold, and exactly at it.
    def zones(n):
        return [zone(damper=LOW, temperature=temperature, target=21.0, now=n)]

    out, _, _ = supervise_for(zones, seconds=SATISFIED_TIME * 3, setpoint=23, baseline=21, aircon=HEAT_ON)
    assert moves(out) == []
