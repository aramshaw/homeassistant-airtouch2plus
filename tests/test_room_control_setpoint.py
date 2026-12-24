"""Issue #110: the start and the set-point rules (pure module), in both modes.

Each case is written once, as how far off target each room is: `off` is
positive when the room is under-served (too warm when cooling, too cool when
heating) and negative when over-served. MODES runs it cooling and heating. The
rooms and temperatures are made up.

"start: average of the rooms, halves the lower-effort way, dampers at 100%" -> average_target and tick tests
"every room over-served, dampers at minimum: one step easier" -> easing off tests
"a damper the airflow floor holds open counts as at its minimum" (#75) -> floor tests
"a room under-served at 100%, no longer improving: one step harder" -> pushing tests
"75 minutes between moves" -> wait tests
"limit measured from the average room target" -> limit tests
"rooms that are off or stale are left out" -> room tests
"saved options still load" -> test_saved_options_from_before_still_load
The runner's part (starts, sends, changes by hand): test_room_control_runner.py.
The simulated house: test_room_control_closed_loop.py.
"""
from dataclasses import replace

import pytest

from custom_components.airtouch2plus.room_control import (
    SETPOINT_WAIT,
    Aircon,
    Config,
    Mode,
    Reason,
    SetpointState,
    Snapshot,
    Zone,
    ZoneState,
    average_target,
    config_from_options,
    supervise,
    tick,
)

CONFIG = Config()
LOW = 30  # the lowest damper setting
TARGET = 22.0
WAIT = 75 * 60.0
HALL_OPEN = (100,)  # a zone without a sensor: the airflow floor needs nothing
MODES = pytest.mark.parametrize("mode", [Mode.COOL, Mode.HEAT], ids=["cooling", "heating"])


def room(mode, off, damper, zone_id=1, now=0.0, **kwargs):
    temperature = TARGET + off if mode is Mode.COOL else TARGET - off
    values = {"on": True, "temperature": temperature, "reported_at": now, "target": TARGET, **kwargs}
    return Zone(zone_id=zone_id, damper=damper, **values)


def snap(mode, rooms, now=0.0, other_dampers=HALL_OPEN, on=True, connected=True, **spill):
    return Snapshot(now=now, aircon=Aircon(on=on, connected=connected, mode=mode), zones=tuple(rooms),
                    other_dampers=other_dampers, **spill)


def easier(mode, degrees=1):
    """A set-point `degrees` the lower-effort way from the average, 22."""
    return 22 + degrees if mode is Mode.COOL else 22 - degrees


def decide(mode, rooms, *, setpoint=22, average=22, state=SetpointState(), config=CONFIG, now=0.0, **kwargs):
    rec, _ = supervise(snap(mode, rooms, now, **kwargs), setpoint, average, state, config)
    return rec.setpoint, rec.reason


def supervise_for(mode, rooms_at, *, minutes, setpoint=22, state=SetpointState(), start=0, config=CONFIG):
    """Tick once a minute as the runner does: a move becomes the set-point and
    starts the wait. Returns [(minute, set-point, reason)] of the moves, the
    last recommendation and the state."""
    out, rec = [], None
    for minute in range(start, start + minutes + 1):
        now = minute * 60.0
        rec, state = supervise(snap(mode, rooms_at(minute), now), setpoint, 22, state, config)
        if rec.setpoint is not None:
            setpoint = rec.setpoint
            state = replace(state, last_move=now)
            out.append((minute, setpoint, rec.reason))
    return out, rec, state


# The start


@pytest.mark.parametrize("targets, cooling, heating", [
    ((22.0, 24.0), 23, 23),
    ((22.0, 23.0), 23, 22),  # a half: up when cooling, down when heating
    ((22.0, 22.0, 23.0), 22, 22),
    ((22.0, 23.0, 23.0), 23, 23),
    ((21.1, 21.9), 22, 21),  # a half, through floating point
])
def test_the_average_target_is_in_whole_degrees_with_a_half_going_the_easy_way(targets, cooling, heating):
    zones = [room(Mode.COOL, 0, 50, z, target=target) for z, target in enumerate(targets)]

    assert average_target(Mode.COOL, zones, 0.0) == cooling
    assert average_target(Mode.HEAT, zones, 0.0) == heating


@MODES
def test_the_average_leaves_out_rooms_that_are_off_or_have_no_usable_reading(mode):
    zones = [room(mode, 0, 50, 1), room(mode, 0, 50, 2, target=26.0, on=False),
             room(mode, 0, 50, 3, target=26.0, reported_at=-CONFIG.stale_after - 1),
             room(mode, 0, 50, 4, target=26.0, temperature=None)]

    assert average_target(mode, zones, 0.0) == 22
    assert average_target(mode, zones[1:], 0.0) is None


def test_there_is_no_average_in_a_mode_room_control_does_not_serve():
    assert average_target(Mode.OTHER, [room(Mode.COOL, 0, 50)], 0.0) is None


@MODES
@pytest.mark.parametrize("off", [-2.0, 0.0, 2.0])
def test_a_start_opens_every_controlled_zone_fully(mode, off):
    recs, state = tick(snap(mode, [room(mode, off, LOW), room(mode, off, 100, 2)]), {}, CONFIG, start=True)

    assert (recs[1].damper, recs[1].reason) == (100, Reason.STARTED)
    assert (recs[2].damper, recs[2].reason) == (None, Reason.STARTED)  # already there
    assert state[1].last_change == 0.0


@MODES
def test_a_start_leaves_off_and_stale_zones_alone(mode):
    rooms = [room(mode, 0, LOW, 1, on=False), room(mode, 0, LOW, 2, reported_at=-CONFIG.stale_after - 1)]
    recs, _ = tick(snap(mode, rooms), {}, CONFIG, start=True)

    assert [recs[z].damper for z in (1, 2)] == [None, None]
    assert [recs[z].reason for z in (1, 2)] == [Reason.ZONE_OFF, Reason.SENSOR_STALE]


@MODES
def test_after_a_start_an_over_served_room_closes_from_fully_open(mode):
    """The loop carries on from 100, not from what the damper was before."""
    before = {1: ZoneState(integral=LOW, last_tick=-60.0)}
    _, state = tick(snap(mode, [room(mode, -1.0, LOW)]), before, CONFIG, start=True)
    now = CONFIG.min_interval
    recs, _ = tick(snap(mode, [room(mode, -1.0, 100, now=now)], now), state, CONFIG)

    # 100, less 15 for the room being 1 °C over, less what 5 minutes add (15).
    assert recs[1].damper == 70


@MODES
def test_half_a_degree_crosses_the_damper_range_in_about_40_minutes(mode):
    state, damper, minute = {}, LOW, 0
    while damper < 100:
        now = minute * 60.0
        recs, state = tick(snap(mode, [room(mode, 0.5, damper, now=now)], now), state, CONFIG)
        damper = recs[1].damper or damper
        minute += 1
    assert 35 <= minute <= 45


# Easing off


@MODES
def test_every_room_over_served_at_the_lowest_setting_eases_off(mode):
    """With a zone without a sensor open: the failure #110 was filed for."""
    rooms = [room(mode, -0.6, LOW, 1), room(mode, -2.0, LOW, 2)]

    assert decide(mode, rooms) == (easier(mode), Reason.EASING_OFF)


@MODES
@pytest.mark.parametrize("off", [-0.5, -0.3, 0.0, 0.4, 3.0])
def test_one_room_not_over_served_holds_the_set_point(mode, off):
    """Exactly the short threshold isn't past it."""
    rooms = [room(mode, -2.0, LOW, 1), room(mode, off, LOW, 2)]

    assert decide(mode, rooms) == (None, Reason.HOLDING)


@MODES
def test_floating_point_noise_at_the_threshold_does_not_count(mode):
    # 16.1 - 15.6 is a hair over 0.5.
    over = room(mode, 0, LOW, temperature=15.6 if mode is Mode.COOL else 16.1,
                target=16.1 if mode is Mode.COOL else 15.6)

    assert decide(mode, [over]) == (None, Reason.HOLDING)


@MODES
@pytest.mark.parametrize("damper", [LOW + 5, 60, 100])
def test_one_damper_above_the_lowest_setting_holds_the_set_point(mode, damper):
    rooms = [room(mode, -2.0, LOW, 1), room(mode, -2.0, damper, 2)]

    assert decide(mode, rooms) == (None, Reason.HOLDING)


@MODES
def test_a_damper_below_the_lowest_setting_counts(mode):
    assert decide(mode, [room(mode, -2.0, LOW - 10)]) == (easier(mode), Reason.EASING_OFF)


@MODES
@pytest.mark.parametrize("zone_min", [0, 5])
@pytest.mark.parametrize("damper, eases", [(5, True), (10, False)])
def test_with_a_lowest_setting_of_0_the_lowest_damper_sent_counts(mode, zone_min, damper, eases):
    """Room control never sends a damper below 5%."""
    setpoint, _ = decide(mode, [room(mode, -2.0, damper)], config=replace(CONFIG, zone_min=zone_min))

    assert setpoint == (easier(mode) if eases else None)


# A damper the airflow floor (100% in total) holds open (#75)


@MODES
@pytest.mark.parametrize("dampers, others, spill, eases", [
    ((LOW, 70), (), None, True),  # 30 + 70 = 100
    ((LOW, 75), (), None, False),  # a step more than the floor needs
    ((LOW, LOW, 40), (), None, True),
    ((LOW, LOW, 40), (50,), None, False),  # another zone is open: the floor needs nothing
    ((70, 70), (), None, False),  # neither is held open
    ((20, LOW, 50), (), None, True),  # one below the lowest setting
    ((LOW, 40), (33,), None, True),  # 37, rounded up to the step
    ((LOW, 40), (), 30, True),  # the uncontrolled spill zone counts
    ((LOW, 40), (), 60, False),
])
def test_a_damper_the_floor_holds_open_counts_as_at_its_minimum(mode, dampers, others, spill, eases):
    rooms = [room(mode, -2.0, damper, z) for z, damper in enumerate(dampers, 1)]
    zone = {} if spill is None else {"spill_zone": 9, "spill_damper": spill}

    setpoint, _ = decide(mode, rooms, other_dampers=others, **zone)
    assert setpoint == (easier(mode) if eases else None)


@MODES
@pytest.mark.parametrize("left_out, damper, eases", [
    ({"reported_at": -CONFIG.stale_after - 1}, LOW, True),  # stale but on: 30 + 30 + 40
    ({"reported_at": -CONFIG.stale_after - 1}, 100, False),
    ({"on": False}, 100, True),  # off: no air, so it doesn't count
])
def test_a_room_left_out_still_counts_towards_the_floor_only_while_it_is_on(mode, left_out, damper, eases):
    rooms = [room(mode, 0, damper, 1, **left_out), room(mode, -2.0, LOW, 2), room(mode, -2.0, 40, 3)]

    setpoint, _ = decide(mode, rooms, other_dampers=())
    assert setpoint == (easier(mode) if eases else None)


# Pushing harder


def stuck(mode, off=2.0, damper=100):
    return lambda minute: [room(mode, off, damper, now=minute * 60.0)]


@MODES
def test_a_room_stuck_at_full_opening_pushes_once_watched_for_the_wait(mode):
    out, _, _ = supervise_for(mode, stuck(mode), minutes=75)

    assert out == [(75, easier(mode, -1), Reason.ROOM_SHORT)]


@MODES
@pytest.mark.parametrize("off, damper", [(2.0, 95), (0.5, 100), (-2.0, 100)])
def test_a_room_with_opening_left_or_within_the_threshold_does_not_push(mode, off, damper):
    out, rec, _ = supervise_for(mode, stuck(mode, off, damper), minutes=200)

    assert (out, rec.reason) == ([], Reason.HOLDING)


@MODES
def test_one_stuck_room_is_enough_and_wins_over_the_others(mode):
    def rooms(minute):
        return [*stuck(mode)(minute), room(mode, -3.0, LOW, 2, now=minute * 60.0)]

    out, _, _ = supervise_for(mode, rooms, minutes=75)

    assert out == [(75, easier(mode, -1), Reason.ROOM_SHORT)]


@MODES
@pytest.mark.parametrize("gain, pushes", [(0.3, False), (0.2, True), (-0.5, True)])
def test_a_room_three_tenths_nearer_than_75_minutes_ago_is_improving(mode, gain, pushes):
    """5 °C off, and `gain` nearer every 75 minutes."""
    def rooms(minute):
        return [room(mode, 5.0 - gain * (minute // 75), 100, now=minute * 60.0)]

    # The reading changes on the minute the wait is up, so the comparison is
    # always one whole gain.
    out, _, _ = supervise_for(mode, rooms, minutes=75)

    assert bool(out) is pushes


@MODES
def test_a_room_that_stops_improving_pushes_75_minutes_later(mode):
    def rooms(minute):
        return [room(mode, 4.0 - 0.02 * min(minute, 100), 100, now=minute * 60.0)]

    out, _, _ = supervise_for(mode, rooms, minutes=200)

    # 0.3 °C is 15 minutes of improvement: gone from the last 75 at 161.
    assert [minute for minute, _, _ in out] == [161]


@MODES
def test_a_sensor_silent_for_hours_does_not_block_the_push(mode):
    """One report at minute 0, then nothing: it reports only on change."""
    def rooms(minute):
        return [room(mode, 2.0, 100, reported_at=0.0)]

    out, _, _ = supervise_for(mode, rooms, minutes=240)

    assert [minute for minute, _, _ in out] == [75, 150, 225]


# The wait


@MODES
@pytest.mark.parametrize("rooms_at, setpoints", [
    (lambda mode: lambda minute: [room(mode, -2.0, LOW, now=minute * 60.0)], (1, 2, 3)),
    (stuck, (-1, -2, -3)),
], ids=["easing off", "pushing"])
def test_moves_the_same_way_are_75_minutes_apart(mode, rooms_at, setpoints):
    out, rec, _ = supervise_for(mode, rooms_at(mode), minutes=400)

    first = out[0][0]
    assert [(minute, setpoint) for minute, setpoint, _ in out] == [
        (first + 75 * i, easier(mode, degrees)) for i, degrees in enumerate(setpoints)]
    assert rec.reason is Reason.AT_LIMIT


@MODES
def test_the_wait_applies_when_the_way_changes_too(mode):
    """A push at 75, then the room is over-served at the lowest setting."""
    def rooms(minute):
        return stuck(mode)(minute) if minute <= 75 else [room(mode, -2.0, LOW, now=minute * 60.0)]

    out, _, _ = supervise_for(mode, rooms, minutes=200)

    assert out == [(75, easier(mode, -1), Reason.ROOM_SHORT), (150, 22, Reason.EASING_OFF)]


@MODES
@pytest.mark.parametrize("since, moves", [(WAIT - 1, False), (WAIT, True), (None, True)])
def test_easing_off_goes_at_once_with_no_move_to_wait_for(mode, since, moves):
    now = 100_000.0
    state = SetpointState(last_move=None if since is None else now - since)

    setpoint, reason = decide(mode, [room(mode, -2.0, LOW, now=now)], state=state, now=now)
    assert (setpoint, reason) == ((easier(mode), Reason.EASING_OFF) if moves else (None, Reason.HOLDING))


def test_the_wait_is_75_minutes():
    assert SETPOINT_WAIT == WAIT


# The limits


@MODES
@pytest.mark.parametrize("off, damper, way", [(-2.0, LOW, 1), (2.0, 100, -1)])
def test_the_set_point_stops_at_the_furthest_move_from_the_average(mode, off, damper, way):
    out, rec, _ = supervise_for(
        mode, stuck(mode, off, damper), minutes=300, config=replace(CONFIG, max_offset=2))

    assert out[-1][1] == easier(mode, 2 * way)
    assert (rec.setpoint, rec.reason) == (None, Reason.AT_LIMIT)


@MODES
@pytest.mark.parametrize("setpoint, expected", [(22, 2), (23, 3), (24, 3)])
def test_a_bigger_step_stops_at_the_limit(mode, setpoint, expected):
    step = replace(CONFIG, setpoint_step=2)
    at = setpoint if mode is Mode.COOL else 44 - setpoint

    assert decide(mode, [room(mode, -2.0, LOW)], setpoint=at, config=step)[0] == easier(mode, expected)


@pytest.mark.parametrize("mode, average, expected", [(Mode.COOL, 34, 35), (Mode.HEAT, 11, 10)])
def test_the_set_point_never_leaves_the_aircon_range(mode, average, expected):
    rooms = [room(mode, -2.0, LOW)]

    assert decide(mode, rooms, setpoint=average, average=average)[0] == expected
    assert decide(mode, rooms, setpoint=expected, average=average) == (None, Reason.AT_LIMIT)


@MODES
def test_a_set_point_outside_the_limits_never_moves_the_wrong_way(mode):
    """8 °C easier than the average, by hand or after a target change: easing
    off doesn't bring it back in. A push does, straight to the limit."""
    outside = easier(mode, 8)
    _, _, watched = supervise_for(mode, stuck(mode), minutes=74)

    assert decide(mode, [room(mode, -2.0, LOW)], setpoint=outside) == (None, Reason.AT_LIMIT)
    assert decide(mode, [room(mode, 2.0, 100, now=WAIT)], setpoint=outside, state=watched, now=WAIT) == (
        easier(mode, 3), Reason.ROOM_SHORT)


# Rooms left out, and pauses


@MODES
@pytest.mark.parametrize("left_out", [
    {"on": False}, {"reported_at": -CONFIG.stale_after - 1}, {"temperature": None, "reported_at": None},
], ids=["off", "stale", "no reading"])
def test_a_room_left_out_neither_pushes_nor_blocks_easing_off(mode, left_out):
    out_of_it = room(mode, 5.0, 100, 1, **left_out)
    _, _, state = supervise_for(mode, stuck(mode, 5.0), minutes=74)
    over = room(mode, -2.0, LOW, 2, now=WAIT)

    assert decide(mode, [out_of_it, over], state=state, now=WAIT) == (easier(mode), Reason.EASING_OFF)
    assert decide(mode, [out_of_it], state=state, now=WAIT) == (None, Reason.NO_ROOMS)


# What a room's 75 minute watch survives: a stuck room is seen for an hour, then
# comes a gap, then it is back.
OFF = {"on": False}
STALE = {"reported_at": -CONFIG.stale_after - 1}
NO_READING = {"temperature": None, "reported_at": None}


def push_after_a_gap(mode, gap, aircon, zone, reason):
    """The minute of the push, with the last tick before the gap at minute 60
    and the first after it `gap` minutes later."""
    _, _, state = supervise_for(mode, stuck(mode), minutes=60)
    for minute in range(61, 60 + gap):
        rooms = [replace(z, **zone) for z in stuck(mode)(minute)] if zone is not None else []
        rec, state = supervise(snap(**{"mode": mode, "rooms": rooms, "now": minute * 60.0, **aircon}), 22, 22, state)
        assert (rec.setpoint, rec.reason) == (None, reason)
    out, _, _ = supervise_for(mode, stuck(mode), minutes=100, start=60 + gap, state=state)
    return out[0][0]


GAPS = pytest.mark.parametrize("aircon, zone, reason", [
    ({"connected": False}, {}, Reason.DISCONNECTED),
    ({}, NO_READING, Reason.NO_ROOMS),
    ({}, STALE, Reason.NO_ROOMS),
], ids=["disconnected", "no reading", "stale"])


@MODES
@GAPS
def test_a_short_gap_does_not_restart_a_rooms_watch(mode, aircon, zone, reason):
    assert push_after_a_gap(mode, 15, aircon, zone, reason) == 75


@MODES
@GAPS
def test_a_gap_over_15_minutes_restarts_a_rooms_watch(mode, aircon, zone, reason):
    assert push_after_a_gap(mode, 16, aircon, zone, reason) == 60 + 16 + 75


@MODES
@pytest.mark.parametrize("aircon, zone, reason", [
    (OFF, {}, Reason.AIRCON_OFF),
    ({"mode": Mode.OTHER}, {}, Reason.MODE_NOT_SERVED),
    ({}, OFF, Reason.NO_ROOMS),
    ({}, None, Reason.NO_ROOMS),
], ids=["aircon off", "mode not served", "zone off", "held"])
def test_any_other_pause_restarts_a_rooms_watch(mode, aircon, zone, reason):
    assert push_after_a_gap(mode, 2, aircon, zone, reason) == 60 + 2 + 75


@MODES
def test_one_rooms_sensor_gap_leaves_the_other_rooms_watch_alone(mode):
    def rooms(minute):
        first = room(mode, 2.0, 100, 1, now=minute * 60.0, **(NO_READING if 30 <= minute < 60 else {}))
        return [first, room(mode, 2.0, 100, 2, now=minute * 60.0)]

    out, _, _ = supervise_for(mode, rooms, minutes=100)
    assert [minute for minute, _, _ in out] == [75]


# A new target


def steady_then(mode, change):
    """Room 1 at its target with its damper at the lowest setting for 80
    minutes. Then it is 2 °C under-served, its damper fully open."""
    def rooms(minute):
        now = minute * 60.0
        if minute < 80:
            before = {"target": room(mode, 2.0, LOW).temperature} if change == "target" else {}
            return [room(mode, 2.0, LOW, now=now, **before)]
        return [room(mode, 2.0, 100, now=now)]
    return rooms


@MODES
@pytest.mark.parametrize("change, pushed", [("target", 80 + 75), ("damper", 80)])
def test_a_new_target_restarts_the_rooms_watch_and_an_opening_damper_does_not(mode, change, pushed):
    out, _, _ = supervise_for(mode, steady_then(mode, change), minutes=200)

    assert out[0] == (pushed, easier(mode, -1), Reason.ROOM_SHORT)


@MODES
def test_a_new_target_in_one_room_leaves_the_other_rooms_watch_alone(mode):
    def rooms(minute):
        now = minute * 60.0
        return [*stuck(mode)(minute), room(mode, 0.0, 50, 2, now=now, target=TARGET if minute < 40 else 21.9)]

    out, _, _ = supervise_for(mode, rooms, minutes=100)
    assert [minute for minute, _, _ in out] == [75]


# Saved options


def test_saved_options_from_before_still_load():
    """The removed wait settings are ignored; the saved gains are kept."""
    settings = config_from_options({
        "short_time": 1200.0, "satisfied_time": 1200.0, "kp_cool": 10.0, "ki_cool": 0.02, "short_threshold": 1.0})

    assert settings.config == replace(CONFIG, kp_cool=10.0, ki_cool=0.02, short_threshold=1.0)


def test_the_default_gains():
    assert (CONFIG.kp_cool, CONFIG.ki_cool, CONFIG.kp_heat, CONFIG.ki_heat) == (15.0, 0.05, 15.0, 0.05)
