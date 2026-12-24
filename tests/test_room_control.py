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
    Snapshot,
    Zone,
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


LOW = rc._lowest(CONFIG)


# Issue #75: the airflow floor with only controlled zones open.
#
# F3 "demands that change slightly tick to tick: the floor keeps raising the same zone" -> unit (tick, an hour)
# F4 "a zone the floor no longer holds up loses its place: the next raise goes by demand" -> unit (tick)
# F6 "a pause keeps the floor's zone" -> unit (tick)
# The set-point rules with the floor holding a damper open: test_room_control_setpoint.py.


def cold(zone_id, damper, now, temperature=20.0):
    """Cool mode, well below its target: its controller wants the lowest damper."""
    return zone(zone_id, damper=damper, temperature=temperature, target=22.0, now=now)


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
