"""The simulated house drives the real runner and logic end to end (#74, #110).

A minute at a time on a fake clock: see sim_house.py. Rooms, gains and
temperatures are made up. Every scenario is written once, as a cooling day, and
runs in both modes: heating mirrors every temperature about 22 °C (28 °C
becomes 16 °C), so both modes go through the same rules and the same checks.

#110's acceptance criteria:
"the simulated house can heat" -> every test here, `mode` heating
"a 30 to 60 minute delay before the rooms respond" -> `delay`, every scenario
    + test_the_rooms_feel_a_set_point_move_only_after_the_delay
"every room over-served, dampers at minimum, a zone without a sensor open: the set-point eases off"
    -> test_rooms_over_served_beside_an_open_zone_without_a_sensor_ease_the_set_point_off
"the aircon turns on: the first easing-off move goes at once, the next one waits 75 minutes"
    -> test_after_turning_on_the_first_easing_off_move_goes_at_once
"the switch turns on while the aircon runs: a start that changes the set-point counts as a move, else not"
    -> test_a_start_on_a_running_aircon_counts_as_a_move_if_it_changes_the_set_point
"a hot start and a cold start" -> test_a_start_brings_every_room_to_its_target
"the aircon idles at the average target: the set-point climbs until the rooms warm or the limit"
    -> test_an_aircon_that_idles_at_the_average_is_pushed
"once settled, no repeating swing" -> test_the_set_point_settles
"two zones on with the airflow floor holding one open" -> test_two_zones_with_the_floor_holding_one_open_ease_off
"auto changing between cooling and heating is a start" -> test_auto_changing_sides_is_a_start
"a sensor that reports once an hour" -> test_an_hourly_sensor_does_not_cause_repeated_moves,
    test_the_set_point_settles_with_one_hourly_sensor,
    test_with_every_sensor_hourly_no_reading_moves_the_set_point_twice, and one that stays silent for hours doesn't block moves:
    test_a_silent_sensor_does_not_block_moves
a lost connection (PR #111) -> test_a_dropout_an_hour_for_a_day_does_not_stop_the_pushes,
    test_a_start_lost_with_the_connection_still_happens
"a stale sensor leaves its room out" -> test_a_room_whose_sensor_dies_is_left_out
"""
import time

import pytest
from airtouch2.protocol.at2plus.enums import AcMode
from sim_house import House, Room

from custom_components.airtouch2plus.room_control import Config, Reason

CONFIG = Config()
HOUR = 60
LOWEST = 30
WAIT = 75  # minutes between set-point moves
MODES = pytest.mark.parametrize("mode", [AcMode.COOL, AcMode.HEAT], ids=["cooling", "heating"])
DELAYS = pytest.mark.parametrize("delay", [30, 45, 60])


def flip(mode, temperature):
    """A cooling scenario's temperature, or its mirror about 22 °C when heating."""
    return temperature if mode is AcMode.COOL else 44 - temperature


def run(mode, rooms, minutes, *, setpoint=24, outside=lambda minute: 36.0, return_offset=1.0, delay=45,
        on_minute=None, **kwargs):
    """Run a scenario given in cooling terms: the aircon turns on, or with
    `running` it has been running at `setpoint`. Fails if it takes two seconds
    or more of real time."""
    for room in rooms:
        room.temperature = flip(mode, room.temperature)
        room.target = None if room.target is None else flip(mode, room.target)
    started = time.perf_counter()
    house = House(
        rooms, setpoint=flip(mode, setpoint), outside=lambda minute: flip(mode, outside(minute)),
        return_offset=return_offset if mode is AcMode.COOL else -return_offset,
        mode=mode, response_delay=delay, config=CONFIG, **kwargs)
    house.run(minutes, on_minute)
    assert time.perf_counter() - started < 2.0
    return house


def off(house, record, zone_id):
    """How far under-served the room was: positive when too warm (cooling) or
    too cool (heating)."""
    gap = record.temperatures[zone_id] - house.rooms[zone_id].target
    return -gap if house.heating() else gap


def sensed(house):
    return [z for z, room in house.rooms.items() if room.target is not None]


def moves(house, mode):
    """Each set-point sent, in cooling terms: (minute, set-point, reason)."""
    return [(r.minute, flip(mode, r.setpoint_sent), r.setpoint_reason)
            for r in house.history if r.setpoint_sent is not None]


def warm_rooms():
    """Every room 3 to 5 °C under-served; the average target is 24 (23.6)."""
    return [Room(1, "Room A", 23.0, 28.0), Room(2, "Room B", 23.5, 27.5),
            Room(3, "Room C", 24.0, 27.0), Room(4, "Room D", 24.0, 28.0)]


def rooms_beside_an_open_zone():
    """Three rooms at about their targets, and a hall with no sensor, open."""
    return [Room(1, "Room A", 23.0, 23.5), Room(2, "Room B", 23.5, 23.5), Room(3, "Room C", 24.0, 23.5),
            Room(4, "Hall", None, 24.5, leak=0.012)]


def two_rooms():
    """Two zones and nothing else open: at the lowest setting they add up to
    60, so the airflow floor holds one open."""
    return [Room(1, "Room A", 23.0, 24.0), Room(2, "Room B", 23.0, 24.0)]


# How the house stands before the start, in cooling terms: the aircon off, or
# running at some set-point with the switch turned on. The average is 24, or
# 23 for the two rooms.
BEFORE = pytest.mark.parametrize("before", [
    {}, {"setpoint": 20, "running": True}, {"setpoint": 24, "running": True}, {"setpoint": 28, "running": True},
], ids=["off", "at 20", "at 24", "at 28"])

# Return air reads warmer than the rooms in all but the last.
SCENARIOS = {
    "a hot start": (warm_rooms, {}),
    "a hot start, return air 2 warmer": (warm_rooms, {"return_offset": 2.0}),
    "beside an open zone": (rooms_beside_an_open_zone, {"return_offset": 2.0, "outside": lambda minute: 30.0}),
    "two rooms on a mild night": (two_rooms, {"return_offset": 2.0, "outside": lambda minute: 26.0}),
    "the load falling after five hours": (
        warm_rooms, {"outside": lambda minute: 36.0 if minute < 5 * HOUR else 26.0}),
    "an aircon that idles": (warm_rooms, {"return_offset": -2.0}),
}


@MODES
def test_the_rooms_feel_a_set_point_move_only_after_the_delay(mode):
    """The model itself: with room control off, a set-point move changes
    nothing in the rooms until the delay is up."""
    def house(moved):
        rooms = [Room(1, "Room A", flip(mode, 23.0), flip(mode, 25.0))]
        house = House(rooms, setpoint=flip(mode, 24), outside=lambda minute: flip(mode, 36.0),
                      return_offset=0.0, mode=mode, response_delay=45, running=True)
        house.runner.set_enabled(False)
        house.run(120)
        if moved:
            house.set_setpoint_by_hand(flip(mode, 22))
        house.run(90)
        return [r.temperatures[1] for r in house.history[120:]]

    still, moved = house(False), house(True)
    assert moved[:45] == still[:45]
    assert abs(moved[60] - still[60]) >= 0.5


@BEFORE
@DELAYS
@pytest.mark.parametrize("scenario", SCENARIOS)
def test_the_set_point_settles(scenario, delay, before):
    """In the last 12 hours of a day the set-point doesn't move and no room
    ends under-served. In these scenarios it may still go back and forth one
    step with an hour's delay (a room between two whole-degree set-points),
    never further. Other houses can do that at shorter delays too. Heating
    makes exactly the mirrored moves."""
    made = {}
    for mode in (AcMode.COOL, AcMode.HEAT):
        rooms, kwargs = SCENARIOS[scenario]
        house = run(mode, rooms(), 24 * HOUR, delay=delay, **kwargs, **before)
        made[mode] = moves(house, mode)
        late = house.history[12 * HOUR:]
        setpoints = {r.setpoint for r in late}
        assert max(setpoints) - min(setpoints) <= (0 if delay < 60 else 1), f"{mode}: {made[mode]}"
        assert max(off(house, r, z) for r in late for z in sensed(house)) <= 1.5
        if len(setpoints) == 1:
            assert all(off(house, late[-1], z) <= CONFIG.short_threshold for z in sensed(house))
    assert made[AcMode.COOL] == made[AcMode.HEAT]


@MODES
@pytest.mark.parametrize("scenario", SCENARIOS)
def test_the_set_point_settles_with_one_hourly_sensor(scenario, mode):
    rooms, kwargs = SCENARIOS[scenario]
    rooms = rooms()
    rooms[0].report_every = HOUR
    house = run(mode, rooms, 24 * HOUR, **kwargs)

    late = [move for move in moves(house, mode) if move[0] > 12 * HOUR]
    assert len(late) <= 1, f"a repeating swing: {late}"


@MODES
@pytest.mark.parametrize("scenario", SCENARIOS)
def test_with_every_sensor_hourly_no_reading_moves_the_set_point_twice(scenario, mode):
    """An hour between readings on top of the rooms' own delay is more than
    the wait, so the set-point need not settle here: see the guide. It is
    still never moved twice on one reading."""
    rooms, kwargs = SCENARIOS[scenario]
    rooms = rooms()
    for room in rooms:
        room.report_every = HOUR
    house = run(mode, rooms, 24 * HOUR, **kwargs)

    minutes = [minute for minute, _, reason in moves(house, mode) if reason is not Reason.STARTED]
    assert minutes
    assert all(later - earlier >= WAIT for earlier, later in zip(minutes, minutes[1:]))


@MODES
@DELAYS
def test_a_start_brings_every_room_to_its_target(mode, delay):
    """Dampers open fully, the set-point goes to the average target, and it
    doesn't run to its limit while the rooms are still improving."""
    house = run(mode, warm_rooms(), 4 * HOUR, setpoint=26, delay=delay)

    first = house.history[0]
    assert (first.setpoint_reason, flip(mode, first.setpoint_sent)) == (Reason.STARTED, 24)
    assert house.history[1].dampers == {1: 100, 2: 100, 3: 100, 4: 100}
    assert min(setpoint for _, setpoint, _ in moves(house, mode)) > 24 - CONFIG.max_offset
    for zone_id in sensed(house):
        assert any(abs(off(house, r, zone_id)) <= CONFIG.deadband for r in house.history)


@MODES
def test_rooms_over_served_beside_an_open_zone_without_a_sensor_ease_the_set_point_off(mode):
    """The failure #110 was filed for: every room over-served at the lowest
    damper, the hall open with no sensor, and the set-point where it began."""
    house = beside_an_open_zone(mode)

    minute, setpoint, reason = moves(house, mode)[0]
    record = house.history[minute - 1]
    assert (setpoint, reason) == (25, Reason.EASING_OFF)
    assert eased_off_due(house, record)
    assert all(4 not in r.dampers_sent for r in house.history), "the zone without a sensor was adjusted"


def beside_an_open_zone(mode, **kwargs):
    return run(mode, rooms_beside_an_open_zone(), 6 * HOUR, return_offset=3.0, outside=lambda minute: 30.0, **kwargs)


def eased_off_due(house, record):
    """Every controlled room over-served with its damper at the lowest setting."""
    return all(off(house, record, z) < -CONFIG.short_threshold and record.dampers[z] == LOWEST for z in sensed(house))


@MODES
def test_after_turning_on_the_first_easing_off_move_goes_at_once(mode):
    """At the first minute its conditions hold, though the start itself moved
    the set-point (from 26) less than 75 minutes before. The next one waits."""
    house = beside_an_open_zone(mode, setpoint=26)

    start, first, second = moves(house, mode)[:3]
    assert start == (1, 24, Reason.STARTED)
    assert first[0] == next(r.minute for r in house.history if eased_off_due(house, r))
    assert first[0] < WAIT and first[1:] == (25, Reason.EASING_OFF)
    assert second[0] - first[0] >= WAIT
    assert any(eased_off_due(house, r) for r in house.history[first[0]:second[0] - 1]), "nothing had to wait"


@MODES
@pytest.mark.parametrize("before, waits", [(20, True), (24, False)], ids=["changes it", "leaves it"])
def test_a_start_on_a_running_aircon_counts_as_a_move_if_it_changes_the_set_point(mode, before, waits):
    house = beside_an_open_zone(mode, setpoint=before, running=True)

    due = next(r.minute for r in house.history if eased_off_due(house, r))
    first = next(minute for minute, _, reason in moves(house, mode) if reason is Reason.EASING_OFF)
    assert due < 1 + WAIT
    assert first >= 1 + WAIT if waits else first == due


@MODES
def test_two_zones_with_the_floor_holding_one_open_ease_off(mode):
    house = run(mode, two_rooms(), 3 * HOUR, setpoint=23, return_offset=2.0, outside=lambda minute: 26.0)

    minute, setpoint, reason = moves(house, mode)[0]
    dampers = house.history[minute - 1].dampers
    assert (setpoint, reason) == (24, Reason.EASING_OFF)
    assert sum(dampers.values()) == CONFIG.airflow_floor and max(dampers.values()) > LOWEST


@MODES
def test_an_aircon_that_idles_at_the_average_is_pushed(mode):
    """Return air on the right side of the average target while every room is
    on the wrong side: the aircon idles until the set-point is pushed, a step
    at a time, to the limit at most."""
    house = run(mode, warm_rooms(), 6 * HOUR, setpoint=24, return_offset=-3.0)

    pushed = moves(house, mode)
    assert [setpoint for _, setpoint, _ in pushed] == [23, 22, 21]
    assert all(reason is Reason.ROOM_SHORT for _, _, reason in pushed)
    assert all(later[0] - earlier[0] >= WAIT for earlier, later in zip(pushed, pushed[1:]))
    assert house.history[-1].setpoint == flip(mode, 24 - CONFIG.max_offset)


@MODES
def test_a_dropout_an_hour_for_a_day_does_not_stop_the_pushes(mode):
    """The same house, with the connection down for 5 minutes every hour. A
    push lost with the connection goes out again."""
    house = run(mode, warm_rooms(), 24 * HOUR, return_offset=-3.0, down=lambda minute: minute % HOUR >= 55)

    pushed = moves(house, mode)
    assert list(dict.fromkeys(setpoint for _, setpoint, _ in pushed)) == [23, 22, 21]
    assert pushed[-1][0] < 6 * HOUR
    assert house.history[-1].setpoint == flip(mode, 24 - CONFIG.max_offset)


@MODES
def test_a_start_lost_with_the_connection_still_happens(mode):
    """The aircon turns on at 20 and the connection drops within the minute."""
    house = run(mode, warm_rooms(), 4 * HOUR, setpoint=20, down=lambda minute: 2 <= minute < 7)

    assert [move[:2] for move in moves(house, mode)][:2] == [(1, 24), (7, 24)]
    assert house.history[7].setpoint == flip(mode, 24)
    for zone_id in sensed(house):
        assert any(abs(off(house, r, zone_id)) <= CONFIG.deadband for r in house.history)


@MODES
def test_a_silent_sensor_does_not_block_moves(mode):
    """The same house with sensors that only report every five hours, as ones
    that report on change do in a steady room."""
    rooms = warm_rooms()
    for room in rooms:
        room.report_every = 5 * HOUR
    house = run(mode, rooms, 5 * HOUR, return_offset=-3.0)

    assert [setpoint for _, setpoint, _ in moves(house, mode)] == [23, 22, 21]


def test_auto_changing_sides_is_a_start():
    def change(house):
        if house.minute == 3 * HOUR:
            house.change_mode(AcMode.AUTO_HEAT)

    house = House([Room(1, "Room A", 22.0, 26.0), Room(2, "Room B", 23.0, 26.0)], setpoint=25,
                  outside=lambda minute: 34.0 if minute < 3 * HOUR else 8.0, mode=AcMode.AUTO_COOL)
    house.run(4 * HOUR, change)

    starts = [(r.minute, r.setpoint_reason, r.setpoint_sent) for r in house.history
              if r.setpoint_reason is Reason.STARTED]
    # The average is 22.5: up to 23 when cooling, down to 22 when heating.
    assert starts == [(1, Reason.STARTED, 23), (3 * HOUR + 1, Reason.STARTED, 22)]
    assert house.history[3 * HOUR + 1].dampers == {1: 100, 2: 100}


@MODES
def test_an_hourly_sensor_does_not_cause_repeated_moves(mode):
    """The room improves the whole time, but its sensor repeats each reading
    for an hour: that isn't a room that has stopped improving."""
    rooms = [Room(1, "Room A", 23.0, 28.0, report_every=60), Room(2, "Room B", 24.0, 25.0)]
    house = run(mode, rooms, 4 * HOUR, setpoint=24, max_output=0.2, outside=lambda minute: 30.0)

    pushes = [move for move in moves(house, mode) if move[2] is Reason.ROOM_SHORT]
    assert pushes == [], "the set-point was pushed while the room was improving"


@MODES
def test_a_room_whose_sensor_dies_is_left_out(mode):
    rooms = warm_rooms()
    rooms[0].sensor_dies = HOUR
    house = run(mode, rooms, 4 * HOUR)

    assert all(1 not in r.dampers_sent for r in house.history[HOUR:])
    assert any(set(r.dampers_sent) & {2, 3, 4} for r in house.history[HOUR:])


@MODES
def test_room_control_sends_nothing_but_dampers_and_the_set_point(mode):
    """sim_house fails a run on any other command."""
    house = run(mode, warm_rooms(), 6 * HOUR)

    assert {name for name, _ in house.client.commands} <= {"set_damp", "set_setpoint"}
    for record in house.history:
        assert all(damper >= 5 for damper in record.dampers_sent.values())


def test_a_damper_changed_by_hand_is_held_for_the_hold_time():
    def console(house):
        if house.minute == 2 * HOUR:
            house.set_damper_by_hand(2, 100)

    house = run(AcMode.COOL, warm_rooms(), 5 * HOUR, on_minute=console)

    changed = 2 * HOUR + 1  # the first status showing it
    assert all(2 not in r.dampers_sent for r in house.history[changed:changed + HOUR - 1])
    assert any(2 in r.dampers_sent for r in house.history[changed + HOUR:])


@MODES
def test_a_set_point_changed_by_hand_is_carried_on_from_after_the_wait(mode):
    """Set 3 °C the easy way by hand: the rooms fall behind, and the next move
    is one step back from the hand-set value, after the wait."""
    def console(house):
        if house.minute == 6 * HOUR:
            house.set_setpoint_by_hand(flip(mode, 26))

    house = run(mode, warm_rooms(), 10 * HOUR, on_minute=console, delay=30)

    changed = 6 * HOUR + 1
    minute, setpoint, reason = next(move for move in moves(house, mode) if move[0] >= changed)
    assert minute >= changed + WAIT
    assert (setpoint, reason) == (25, Reason.ROOM_SHORT)
