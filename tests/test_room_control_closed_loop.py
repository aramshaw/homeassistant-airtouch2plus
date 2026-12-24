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
"a hot start and a cold start" -> test_a_start_brings_every_room_to_its_target
"the aircon idles at the average target: the set-point climbs until the rooms warm or the limit"
    -> test_an_aircon_that_idles_at_the_average_is_pushed
"once settled, no repeating swing" -> test_the_set_point_settles
"two zones on with the airflow floor holding one open" -> test_two_zones_with_the_floor_holding_one_open_ease_off
"auto changing between cooling and heating is a start" -> test_auto_changing_sides_is_a_start
"a sensor that reports once an hour" -> test_an_hourly_sensor_does_not_cause_repeated_moves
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
MODES = pytest.mark.parametrize("mode", [AcMode.COOL, AcMode.HEAT], ids=["cooling", "heating"])
DELAYS = pytest.mark.parametrize("delay", [30, 45, 60])


def flip(mode, temperature):
    """A cooling scenario's temperature, or its mirror about 22 °C when heating."""
    return temperature if mode is AcMode.COOL else 44 - temperature


def run(mode, rooms, minutes, *, setpoint=24, outside=lambda minute: 36.0, return_offset=1.0, delay=45,
        on_minute=None, **kwargs):
    """Run a scenario given in cooling terms; fails if it takes two seconds or
    more of real time."""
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
                      return_offset=0.0, mode=mode, response_delay=45)
        house.runner.set_enabled(False)
        house.run(120)
        if moved:
            house.set_setpoint_by_hand(flip(mode, 22))
        house.run(90)
        return [r.temperatures[1] for r in house.history[120:]]

    still, moved = house(False), house(True)
    assert moved[:45] == still[:45]
    assert abs(moved[60] - still[60]) >= 0.5


@DELAYS
@pytest.mark.parametrize("scenario", SCENARIOS)
def test_heating_mirrors_cooling(scenario, delay):
    rooms, kwargs = SCENARIOS[scenario]
    cooling, heating = (
        moves(run(mode, rooms(), 8 * HOUR, delay=delay, **kwargs), mode) for mode in (AcMode.COOL, AcMode.HEAT))
    assert cooling == heating


@MODES
@DELAYS
@pytest.mark.parametrize("scenario", SCENARIOS)
def test_the_set_point_settles(scenario, delay, mode):
    """No set-point move in the last 12 hours of a day of steady weather."""
    rooms, kwargs = SCENARIOS[scenario]
    house = run(mode, rooms(), 24 * HOUR, delay=delay, **kwargs)

    late = [move for move in moves(house, mode) if move[0] > 12 * HOUR]
    assert late == [], f"{len(late)} set-point moves after 12 hours: {late}"
    for record in house.history[-HOUR:]:
        assert all(off(house, record, z) <= CONFIG.short_threshold for z in sensed(house))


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
    house = run(mode, rooms_beside_an_open_zone(), 4 * HOUR, setpoint=24, return_offset=2.0,
                outside=lambda minute: 30.0)

    minute, setpoint, reason = moves(house, mode)[0]
    record = house.history[minute - 1]
    assert (setpoint, reason) == (25, Reason.EASING_OFF)
    assert all(off(house, record, z) < -CONFIG.short_threshold and record.dampers[z] == LOWEST for z in (1, 2, 3))
    assert all(4 not in r.dampers_sent for r in house.history), "the zone without a sensor was adjusted"


@MODES
def test_two_zones_with_the_floor_holding_one_open_ease_off(mode):
    house = run(mode, two_rooms(), 3 * HOUR, setpoint=23, return_offset=2.0, outside=lambda minute: 26.0)

    minute, setpoint, reason = moves(house, mode)[0]
    dampers = house.history[minute - 1].dampers
    assert (setpoint, reason) == (24, Reason.EASING_OFF)
    assert sorted(dampers.values()) == [LOWEST, 100 - LOWEST]


@MODES
def test_an_aircon_that_idles_at_the_average_is_pushed(mode):
    """Return air on the right side of the average target while every room is
    on the wrong side: the aircon idles until the set-point is pushed, a step
    at a time, to the limit at most."""
    house = run(mode, warm_rooms(), 6 * HOUR, setpoint=24, return_offset=-3.0)

    pushed = moves(house, mode)
    assert [setpoint for _, setpoint, _ in pushed] == [23, 22, 21]
    assert all(reason is Reason.ROOM_SHORT for _, _, reason in pushed)
    assert all(later[0] - earlier[0] >= 30 for earlier, later in zip(pushed, pushed[1:]))
    assert house.history[-1].setpoint == flip(mode, 24 - CONFIG.max_offset)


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

    assert moves(house, mode) == [], "the set-point moved while the room was improving"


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

    house = run(mode, warm_rooms(), 9 * HOUR, on_minute=console, delay=30)

    changed = 6 * HOUR + 1
    minute, setpoint, reason = next(move for move in moves(house, mode) if move[0] >= changed)
    assert minute >= changed + 30
    assert (setpoint, reason) == (25, Reason.ROOM_SHORT)
