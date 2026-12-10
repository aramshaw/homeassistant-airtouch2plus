"""Issue #100, decision 2: a relaxed move back towards the starting point,
beside #76's, guarded by a trend check.

Zones and temperatures here are made up. Cool mode unless a test says
otherwise; target 22 throughout.

Decision 2 "a night with the load falling: the set-point steps back towards the start"
    -> unit (test_a_cold_room_getting_colder_steps_the_set_point_back_one_step_per_wait)
    + closed loop (test_room_control_closed_loop.py::test_a_night_with_the_load_falling_steps_back_towards_the_start)
Decision 2 "the same night with the load flat: no relaxed_return step"
    -> unit (test_with_no_trend_there_is_no_relaxed_return, test_a_slow_drift_never_adds_up_across_waits)
    + closed loop (test_room_control_closed_loop.py::test_a_night_with_the_load_flat_takes_no_relaxed_step)
Decision 2 "a cold room held open by the airflow floor, on its own, doesn't trigger it"
    -> unit (test_a_cold_room_the_floor_holds_open_does_not_count)
Decision 2 rule: the trend (0.3 °C colder, none 0.3 °C towards short), only short of the start, no room
    short, none more than the deadband warm, a move restarts the wait, never past the start -> unit (below)
Decision 2 "#76's and #74's hot afternoons settle as on master: no relaxed_return step"
    -> closed loop (assert_no_relaxed_return in every hot-afternoon scenario)
Decision 2 "#74's vents-first assertions still hold, and the lift (#93) is unchanged"
    -> closed loop (the shared assertions) + test_room_control_spill.py unchanged
Decision 2 "docs/room-control.md covers both paths and the trend check" -> no test (docs)
"""
from dataclasses import replace

import pytest

from custom_components.airtouch2plus.room_control import (
    TREND,
    Aircon,
    Config,
    Mode,
    Reason,
    SetpointState,
    Snapshot,
    Zone,
    supervise,
)

CONFIG = Config()
COOL_ON = Aircon(on=True, connected=True, mode=Mode.COOL)
HEAT_ON = Aircon(on=True, connected=True, mode=Mode.HEAT)
LOW = 30  # the lowest damper setting
WAIT = 2 * CONFIG.satisfied_time  # the relaxed move back's wait
HALL = (50,)  # an uncontrolled zone, so the airflow floor adds nothing


def zone(zone_id, damper, temperature, now, target=22.0):
    return Zone(zone_id=zone_id, on=True, damper=damper, temperature=temperature, reported_at=now, target=target)


def run(zones_at, *, seconds, setpoint=22, baseline=24, aircon=COOL_ON, other_dampers=HALL, config=CONFIG):
    """Tick once a minute; a recommended set-point becomes the next tick's.
    Returns ([(now, set-point sent, reason)], final set-point)."""
    state, out = SetpointState(), []
    for i in range(int(seconds // 60) + 1):
        now = i * 60.0
        snapshot = Snapshot(now=now, aircon=aircon, zones=tuple(zones_at(now)), other_dampers=other_dampers)
        rec, state = supervise(snapshot, setpoint, baseline, state, config)
        if rec.setpoint is not None:
            out.append((now, rec.setpoint, rec.reason))
            setpoint = rec.setpoint
    return out, setpoint


def colder(start, per_wait):
    """A temperature falling `per_wait` °C each wait, as a sensor reports it (0.1 °C)."""
    return lambda now: round(start - per_wait * now / WAIT, 1)


def night(cold_b, cold_c, at_target=22.0):
    """Zone 1 at its target with its damper low; zones 2 and 3 cold at the
    lowest setting."""
    def zones(now):
        return [zone(1, 40, at_target, now), zone(2, LOW, cold_b(now), now), zone(3, LOW, cold_c(now), now)]
    return zones


def test_trend_is_three_tenths():
    assert TREND == 0.3


def test_a_cold_room_getting_colder_steps_the_set_point_back_one_step_per_wait():
    out, final = run(night(colder(20.5, 0.4), colder(19.5, 0.4)), seconds=WAIT * 3)

    assert out == [(WAIT, 23, Reason.RELAXED_RETURN), (WAIT * 2, 24, Reason.RELAXED_RETURN)]
    assert final == 24  # never past the starting point


def test_the_wait_is_twice_the_satisfied_time():
    out, _ = run(night(colder(20.5, 0.4), colder(19.5, 0.4)), seconds=WAIT - 60)

    assert out == []


def test_with_no_trend_there_is_no_relaxed_return():
    out, final = run(night(lambda now: 20.5, lambda now: 19.5), seconds=WAIT * 6)

    assert out == []
    assert final == 22


def test_a_slow_drift_never_adds_up_across_waits():
    """0.2 °C colder each wait: each wait starts from where the last ended, so
    the drift never reaches the trend however long it runs."""
    out, _ = run(night(colder(20.5, 0.2), colder(19.5, 0.2)), seconds=WAIT * 6)

    assert out == []


def test_one_cold_room_getting_colder_is_enough():
    out, _ = run(night(colder(20.5, 0.4), lambda now: 19.5), seconds=WAIT)

    assert out == [(WAIT, 23, Reason.RELAXED_RETURN)]


def test_a_room_moving_three_tenths_towards_short_stops_it():
    """Zone 1 warms 21.7 to 22.0 over the wait: still within the deadband,
    but moving towards short."""
    def zones(now):
        warming = round(21.7 + 0.3 * now / WAIT, 1)
        return [zone(1, 40, warming, now), zone(2, LOW, colder(20.5, 0.4)(now), now),
                zone(3, LOW, 19.5, now)]

    out, _ = run(zones, seconds=WAIT)

    assert out == []


def test_a_cold_room_the_floor_holds_open_does_not_count():
    """Two zones and nothing else open: the floor holds zone 2 at 70 and it
    gets colder. The floor, not the set-point, is why it is cold."""
    def zones(now):
        return [zone(1, LOW, 22.0, now), zone(2, 70, colder(20.5, 0.6)(now), now)]

    out, _ = run(zones, seconds=WAIT * 3, other_dampers=())

    assert out == []


def test_a_cold_room_one_step_above_the_lowest_setting_still_counts():
    def zones(now):
        return [zone(1, 40, 22.0, now), zone(2, LOW + CONFIG.step, colder(20.5, 0.4)(now), now)]

    out, _ = run(zones, seconds=WAIT)

    assert out == [(WAIT, 23, Reason.RELAXED_RETURN)]


@pytest.mark.parametrize("warm, restarts", [(22.1, False), (22.4, True)])
def test_a_room_more_than_the_deadband_warm_restarts_the_wait(warm, restarts):
    """Zone 1 reads `warm` for one minute halfway through the wait. 0.1 over
    its target doesn't restart it; more than the deadband (0.3) does."""
    blip = WAIT / 2

    def zones(now):
        return night(colder(20.5, 0.4), colder(19.5, 0.4), at_target=warm if now == blip else 22.0)(now)

    out, _ = run(zones, seconds=WAIT * 2)

    assert out[0] == ((blip + 60 + WAIT) if restarts else WAIT, 23, Reason.RELAXED_RETURN)


def test_a_short_room_blocks_it_even_with_a_wide_deadband():
    """Deadband 1.0, wider than the short threshold: zone 1 is short (fully
    open, 0.6 warm) though within the deadband."""
    config = replace(CONFIG, deadband=1.0, short_time=WAIT * 10)

    def zones(now):
        return [zone(1, 100, 22.6, now), zone(2, LOW, colder(20.5, 0.4)(now), now)]

    out, _ = run(zones, seconds=WAIT * 2, config=config)

    assert out == []


def test_a_move_restarts_the_wait_from_the_temperatures_at_the_move():
    """Every room satisfied: #76's move back lands partway through the relaxed
    wait, which starts again from it."""
    state = SetpointState()
    for i in range(int(CONFIG.satisfied_time // 60) + 1):
        now = i * 60.0
        zones = (zone(1, LOW, 21.0, now), zone(2, LOW, colder(20.5, 0.4)(now), now))
        rec, state = supervise(Snapshot(now=now, aircon=COOL_ON, zones=zones, other_dampers=HALL),
                               22, 24, state, CONFIG)

    assert (rec.setpoint, rec.reason) == (23, Reason.SATISFIED)
    assert state.relaxed_since == now
    assert dict(state.relaxed_from) == {1: pytest.approx(-1.0), 2: pytest.approx(colder(20.5, 0.4)(now) - 22.0)}


@pytest.mark.parametrize("aircon, setpoint", [(COOL_ON, 23), (HEAT_ON, 25)])
def test_a_step_never_goes_past_the_starting_point(aircon, setpoint):
    """A 2 °C set-point step from one degree short of the start lands on it."""
    def zones(now):
        drift = 0.4 * now / WAIT
        cold = round(20.5 - drift if aircon is COOL_ON else 23.5 + drift, 1)
        return [zone(1, 40, 22.0, now), zone(2, LOW, cold, now)]

    out, final = run(zones, seconds=WAIT * 2, setpoint=setpoint, aircon=aircon,
                     config=replace(CONFIG, setpoint_step=2))

    assert out == [(WAIT, 24, Reason.RELAXED_RETURN)]
    assert final == 24


def test_only_short_of_the_starting_point():
    """At the starting point, or past it the comfortable way (after a lift),
    a step back would make a cold room colder: no relaxed path."""
    for setpoint in (24, 25):
        out, final = run(night(colder(20.5, 0.4), colder(19.5, 0.4)), seconds=WAIT * 2, setpoint=setpoint)
        assert out == []
        assert final == setpoint


def test_heat_steps_the_set_point_back_down():
    def zones(now):
        warmer = round(23.5 + 0.4 * now / WAIT, 1)
        return [zone(1, 40, 22.0, now), zone(2, LOW, warmer, now)]

    out, _ = run(zones, seconds=WAIT * 3, setpoint=26, baseline=24, aircon=HEAT_ON)

    assert out == [(WAIT, 25, Reason.RELAXED_RETURN), (WAIT * 2, 24, Reason.RELAXED_RETURN)]


def test_a_room_back_from_a_stale_sensor_mid_wait_starts_from_where_it_is():
    """Zone 3's sensor is stale for the first half of the wait. Back, it
    counts from its first fresh reading, not from nothing."""
    def zones(now):
        stale = now < WAIT / 2
        zone_3 = Zone(3, True, LOW, 19.5, -CONFIG.stale_after - 1 if stale else now, 22.0)
        return night(colder(20.5, 0.4), lambda now: 19.5)(now)[:2] + [zone_3]

    out, _ = run(zones, seconds=WAIT)

    assert out == [(WAIT, 23, Reason.RELAXED_RETURN)]


def test_a_caller_that_only_shows_the_move_keeps_the_wait_running():
    """With the switch off nothing is applied: the move stays suggested."""
    zones_at = night(colder(20.5, 0.4), colder(19.5, 0.4))
    state = SetpointState()
    for i in range(int(WAIT // 60) + 2):
        now = i * 60.0
        snapshot = Snapshot(now=now, aircon=COOL_ON, zones=tuple(zones_at(now)), other_dampers=HALL)
        rec, state = supervise(snapshot, 22, 24, state, CONFIG, restart_timers=False)

    assert rec.setpoint == 23 and rec.reason is Reason.RELAXED_RETURN
