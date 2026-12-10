"""Issue #74: a simulated house proves the vents-first process end to end.

The real runner and logic drive the made-up house in sim_house.py, a minute
at a time on a fake clock. Rooms, gains and temperatures are made up. The
assertions check the order of events, not exact temperatures.

AC1 "the real runner and logic drive the scenarios on a fake clock" -> closed loop (sim_house.House)
AC2 "vents first, step limits, rooms reach target, trim-back, return to baseline, no hunting" -> closed loop
AC3 "each scenario under 1 second, no randomness, no real time" -> closed loop (timed; the model has no randomness)
AC4 "fails without set-point sends: the hot afternoon leaves rooms short" -> the hot-afternoon test
AC5 "gate passes" -> the gate itself

Comfort is checked within the band the move-back rule gives (#76), not within
the deadband: the aircon's set-point moves in whole degrees, so when the right
set-point falls between two, room control stays on the cooler one (cooling).
Once settled, no room is more than the short threshold warmer than its target.
Cooler than target, a room can go further: the set-point moves back only once
every room is more than the short threshold cooler than its target. Most
houses here have four zones, so the airflow floor stays out of the way. With
only three zones open the floor holds one damper above the near-minimum
setting: the three-zone houses cover that (#75).

#75 "with only controlled zones open, the set-point moves back and the floor keeps the same zone" -> closed loop
#76 AC1 "hot afternoon: once settled, the set-point stays on one value" -> closed loop (four and three zones)
#76 AC2 "each room within a stated, documented band" -> closed loop (assert_comfortable_from; docs/room-control.md)
#76 AC3 "vents first, step limits and return to baseline still hold" -> the shared assertions, every scenario

#93 AC6 "two-zone night with the floor active: the set-point lifts, then the floor room's overcooling falls"
    -> closed loop (test_a_two_zone_night_lifts_the_set_point_and_the_floor_room_warms_back)
#93 "the same night with an uncontrolled spill zone: the floor opens it first, the lift still settles"
    -> closed loop (test_a_two_zone_night_with_a_spill_zone_opens_it_first_and_lifts)
#93 AC5 "switching off still restores the starting point after a lift" -> closed loop
#93 "#76's hot afternoons still settle; #74's vents-first assertions still hold" -> the existing scenarios,
    with assert_lift_rule added: every move past the baseline follows the lift rule
#93 the evening with only controlled zones open now lifts past the baseline once it is back there
    (test_with_only_controlled_zones_open_the_set_point_returns_to_baseline, changed)

#100 "#76's and #74's hot afternoons settle as on master: no relaxed_return step" -> closed loop
    (assert_no_relaxed_return in each; the evening ones before their load drops)
#100 "a night with the load falling steps back towards the start" -> closed loop
    (test_a_night_with_the_load_falling_steps_back_towards_the_start)
#100 "the same night with the load flat: no relaxed_return step" -> closed loop
    (test_a_night_with_the_load_flat_takes_no_relaxed_step)
#100 every relaxed step follows the rule, trend included -> assert_relaxed_rule, every scenario
"""
import time

import pytest
from sim_house import House, Room

from custom_components.airtouch2plus import room_control as rc
from custom_components.airtouch2plus.room_control import Config

CONFIG = Config()
HOUR = 60
NEAR_MINIMUM = 35  # the lowest damper setting (30) plus one step (5)
BASELINE = 26


def hot_rooms():
    """The hot afternoon: set-point 26, targets 23-24, every room warm."""
    return [
        Room(1, "Room A", 23.0, 27.0),
        Room(2, "Room B", 23.5, 27.0),
        Room(3, "Room C", 24.0, 27.0),
        Room(4, "Room D", 24.0, 27.0),
    ]


def three_alike_rooms():
    """Three zones and nothing else open: at the lowest setting they add up
    to 90, under the airflow floor (#75). The rooms are alike, so their
    demands are near-ties that change from one minute to the next."""
    return [
        Room(1, "Room A", 23.5, 27.0),
        Room(2, "Room B", 23.5, 27.0),
        Room(3, "Room C", 23.5, 27.0),
    ]


def one_hot_room():
    """Room A gains heat three times as fast; the others start near target."""
    return [
        Room(1, "Room A", 23.0, 26.0, leak=0.018),
        Room(2, "Room B", 23.5, 23.8),
        Room(3, "Room C", 24.0, 24.2),
        Room(4, "Room D", 24.0, 24.2),
    ]


def run_house(rooms, minutes, **kwargs):
    """Run a scenario; fails if it takes a second or more of real time."""
    on_minute = kwargs.pop("on_minute", None)
    started = time.perf_counter()
    setpoint = kwargs.pop("setpoint", BASELINE)
    house = House(rooms, setpoint=setpoint, config=kwargs.pop("config", CONFIG), **kwargs)
    house.run(minutes, on_minute)
    assert time.perf_counter() - started < 1.0
    return house


def demand(house, record, zone_id):
    """Cool mode: positive when the room is warmer than its target."""
    return record.temperatures[zone_id] - house.rooms[zone_id].target


def setpoint_moves(house):
    return [r for r in house.history if r.setpoint_sent is not None]


def sensed(house):
    """The zones with a room sensor: the rooms room control controls."""
    return [z for z, room in house.rooms.items() if room.target is not None]


# Shared assertions


def assert_vents_first(house):
    """Every move down follows a room still short with its damper fully open."""
    for record in setpoint_moves(house):
        if record.setpoint_sent < record.setpoint:
            assert any(
                record.dampers[z] >= 100 and demand(house, record, z) > CONFIG.short_threshold
                for z in sensed(house)
            ), f"set-point moved down at minute {record.minute} with no short room fully open"


def assert_step_rules(house, baseline=BASELINE):
    """One step each, at least the short time apart, never past the limit."""
    moves = setpoint_moves(house)
    previous = None
    for record in moves:
        assert abs(record.setpoint_sent - record.setpoint) == CONFIG.setpoint_step
        assert abs(record.setpoint_sent - baseline) <= CONFIG.max_offset
        if previous is not None:
            assert (record.minute - previous.minute) * 60 >= CONFIG.short_time
        previous = record


def floor_need(record, zone_id):
    """The damper the airflow floor needs from one zone, given the other
    zones' dampers in the record, controlled or not (#75). Every zone in these houses is on."""
    others = sum(damper for z, damper in record.dampers.items() if z != zone_id)
    return -(-(CONFIG.airflow_floor - others) // CONFIG.step) * CONFIG.step


def relaxed_steps(house):
    return [r for r in setpoint_moves(house) if r.setpoint_reason is rc.Reason.RELAXED_RETURN]


def assert_no_relaxed_return(house, before=None):
    """No relaxed move back (#100), or none before minute `before`."""
    early = [r.minute for r in relaxed_steps(house) if before is None or r.minute < before]
    assert early == [], f"relaxed_return steps at minutes {early}"


def assert_move_back_only_when_satisfied(house, baseline=BASELINE):
    """A move back up towards the baseline needs every room more than the
    short threshold cooler than its target (#76), its damper near the lowest
    setting or no higher than the airflow floor needs it (#75), unless it is
    the relaxed move back: see assert_relaxed_rule. A move up from the
    baseline or past it is a lift: see assert_lift_rule."""
    for record in setpoint_moves(house):
        if record.setpoint < record.setpoint_sent <= baseline and record.setpoint_reason is not rc.Reason.RELAXED_RETURN:
            assert all(
                demand(house, record, z) < -CONFIG.short_threshold - 1e-9
                and record.dampers[z] <= max(NEAR_MINIMUM, floor_need(record, z))
                for z in sensed(house)
            ), f"set-point moved back at minute {record.minute} with a room not satisfied"
    assert_lift_rule(house, baseline)
    assert_relaxed_rule(house, baseline)


def assert_relaxed_rule(house, baseline=BASELINE):
    """A relaxed move back (#100) is one step up towards the baseline, never
    past it. Every room is no more than the deadband warmer than its target,
    and a room at its lowest setting or one step above, more than the short
    threshold cool, is at least the trend colder than twice the satisfied
    time before, with no room the trend or more warmer."""
    wait = int(2 * CONFIG.satisfied_time // 60)
    for record in relaxed_steps(house):
        assert record.setpoint < record.setpoint_sent <= baseline
        before = house.history[record.minute - 1 - wait]  # history[i] is minute i + 1
        drift = {z: demand(house, record, z) - demand(house, before, z) for z in sensed(house)}
        assert all(demand(house, record, z) <= CONFIG.deadband + 1e-9 for z in sensed(house))
        assert any(
            demand(house, record, z) < -CONFIG.short_threshold and record.dampers[z] <= NEAR_MINIMUM
            and drift[z] <= -rc.TREND + 1e-9
            for z in sensed(house)
        ), f"relaxed step at minute {record.minute} with no cold room getting colder"
        assert all(d < rc.TREND - 1e-9 for d in drift.values()), (
            f"relaxed step at minute {record.minute} with a room warming towards short")


def assert_lift_rule(house, baseline=BASELINE):
    """A move up from the baseline or past it (#93) needs every room at or
    below its target with its damper at or below the headroom, and the zones
    that are on adding up to less than one step over the airflow floor."""
    for record in setpoint_moves(house):
        if record.setpoint_sent > record.setpoint >= baseline:
            assert all(
                demand(house, record, z) <= 1e-9 and record.dampers[z] <= rc.HEADROOM
                for z in sensed(house)
            ), f"set-point lifted at minute {record.minute} with a room warm or without headroom"
            assert sum(record.dampers.values()) < CONFIG.airflow_floor + CONFIG.step, (
                f"set-point lifted at minute {record.minute} with the floor adding no opening")


def assert_no_hunting(house, setpoints_per_hour=3, dampers_per_hour=6):
    """In any hour: at most `setpoints_per_hour` set-point commands, and no
    zone more damper commands than the minimum time between changes allows.
    Over the whole run, at most `dampers_per_hour` per zone on average: half
    what the minimum time allows. No damper below 5%."""
    hours = house.minute / HOUR
    rate_limit = 3600 / CONFIG.min_interval
    for start in range(0, house.minute, HOUR):
        hour = house.history[start:start + HOUR]
        assert sum(r.setpoint_sent is not None for r in hour) <= setpoints_per_hour, f"hour {start // HOUR}"
        for zone_id in house.rooms:
            assert sum(zone_id in r.dampers_sent for r in hour) <= rate_limit, f"zone {zone_id}"
    for zone_id in house.rooms:
        sent = sum(zone_id in r.dampers_sent for r in house.history)
        assert sent <= dampers_per_hour * hours, f"zone {zone_id}: {sent} damper commands"
    for record in house.history:
        assert all(damper >= 5 for damper in record.dampers_sent.values())


def assert_comfortable_from(house, minute, cooler=1.0):
    """From `minute` on, no room more than the short threshold warmer than its
    target (#76), and none more than `cooler` °C cooler (None: no limit)."""
    for record in house.history[minute:]:
        for zone_id in sensed(house):
            off = demand(house, record, zone_id)
            assert off <= CONFIG.short_threshold and (cooler is None or off >= -cooler), (
                f"zone {zone_id} at minute {record.minute}: {record.temperatures[zone_id]} °C")


def assert_settled_from(house, minute):
    """No set-point move from `minute` on (#76)."""
    late = [r.minute for r in setpoint_moves(house) if r.minute >= minute]
    assert late == [], f"the set-point moved at minutes {late}"


def assert_each_room_reaches_target_by(house, minute):
    for zone_id in house.rooms:
        assert any(abs(demand(house, r, zone_id)) <= CONFIG.deadband for r in house.history[:minute]), (
            f"zone {zone_id} never within the deadband of its target")


def assert_trimmed_back(house, zone_id):
    """The zone opened fully, went below its target, and its damper came down."""
    history = house.history
    full = next(i for i, r in enumerate(history) if r.dampers[zone_id] >= 100)
    cold = next(i for i, r in enumerate(history[full:], full) if demand(house, r, zone_id) < -CONFIG.deadband)
    assert any(r.dampers.get(zone_id, 100) < 100 for r in history[cold:])


# Scenarios


def test_hot_afternoon_brings_every_room_to_target_vents_first():
    """Fails without set-point sends: the aircon's own reading is satisfied
    at 26 while every room is short, and the dampers have nothing to share."""
    house = run_house(hot_rooms(), 8 * HOUR)

    assert_each_room_reaches_target_by(house, 2 * HOUR)
    assert_comfortable_from(house, 2 * HOUR)
    assert setpoint_moves(house), "the set-point never moved"
    assert_settled_from(house, 2 * HOUR)
    assert_no_relaxed_return(house)
    assert_vents_first(house)
    assert_step_rules(house)
    assert_move_back_only_when_satisfied(house)
    assert_no_hunting(house)
    for zone_id in house.rooms:
        assert_trimmed_back(house, zone_id)


def test_hot_afternoon_with_only_three_zones_open_settles_too():
    """#76, with #75's airflow floor in play: three zones and nothing else
    open, so the floor holds one damper up and its room runs cooler than the
    others. Before #76 the set-point moved between two degrees every few hours."""
    house = run_house(three_alike_rooms(), 8 * HOUR)

    assert_each_room_reaches_target_by(house, 2 * HOUR)
    assert_comfortable_from(house, 2 * HOUR, cooler=2.0)  # the floor's room runs about 1.5 °C cool
    assert setpoint_moves(house), "the set-point never moved"
    assert_settled_from(house, 2 * HOUR)
    assert_no_relaxed_return(house)
    assert_vents_first(house)
    assert_step_rules(house)
    assert_move_back_only_when_satisfied(house)
    assert_no_hunting(house)


def test_one_hot_room_opens_first_and_the_others_trim_back():
    house = run_house(one_hot_room(), 8 * HOUR)

    first_move = setpoint_moves(house)[0]
    assert first_move.dampers[1] >= 100
    # The hot room reaches its target. The set-point it needs cools the
    # others past theirs, the comfortable way: they close down instead.
    assert any(abs(demand(house, r, 1)) <= CONFIG.deadband for r in house.history[:3 * HOUR])
    for record in house.history[3 * HOUR:]:
        assert abs(demand(house, record, 1)) <= 1.0
        assert all(demand(house, record, z) <= CONFIG.short_threshold for z in (2, 3, 4))
    assert all(house.history[-1].dampers[z] < 100 for z in (2, 3, 4))
    assert_no_relaxed_return(house)
    assert_vents_first(house)
    assert_step_rules(house)
    assert_move_back_only_when_satisfied(house)
    assert_no_hunting(house)


def test_when_the_load_drops_the_set_point_returns_to_baseline():
    """Hot until hour 4, then the evening cools the house from outside."""
    house = run_house(hot_rooms(), 10 * HOUR, outside=lambda minute: 36.0 if minute < 4 * HOUR else 20.0)

    assert min(r.setpoint for r in house.history) < BASELINE
    assert house.history[-1].setpoint == BASELINE
    assert_no_relaxed_return(house, before=4 * HOUR)
    assert_vents_first(house)
    assert_step_rules(house)
    assert_move_back_only_when_satisfied(house)
    assert_no_hunting(house)


def test_with_only_controlled_zones_open_the_set_point_returns_to_baseline():
    """#75: three zones and nothing else open. Once the load drops, the rooms
    are satisfied with every damper at the lowest setting but one, which the
    airflow floor holds up. The set-point still returns to the baseline, and
    the floor keeps holding up the same zone instead of swapping zones.

    #93: back at the baseline, every room is below its target and the floor
    is still adding opening, so the set-point lifts past it, no further than
    the furthest-move limit."""
    evening = 4 * HOUR
    house = run_house(three_alike_rooms(), 10 * HOUR, outside=lambda minute: 36.0 if minute < evening else 20.0)

    lowest = min(range(len(house.history)), key=lambda i: house.history[i].setpoint)
    assert house.history[lowest].setpoint < BASELINE
    assert any(r.setpoint == BASELINE for r in house.history[lowest:]), "never back at the baseline"
    assert house.history[-1].setpoint == BASELINE + CONFIG.max_offset
    assert_no_relaxed_return(house, before=evening)
    assert_vents_first(house)
    assert_step_rules(house)
    assert_move_back_only_when_satisfied(house)
    assert_no_hunting(house)

    # The evening: whenever every zone is at the lowest setting but one, the
    # floor holds up that one, and it is always the same zone.
    lowest = NEAR_MINIMUM - CONFIG.step
    held = []
    for record in house.history[evening:]:
        raised = [z for z, damper in record.dampers.items() if damper > lowest]
        if len(raised) == 1:
            held.append(raised[0])
    assert held, "the floor never held a zone up"
    assert len(set(held)) == 1, f"the floor moved between zones {sorted(set(held))}"
    for zone_id in house.rooms:
        late = sum(zone_id in r.dampers_sent for r in house.history[-4 * HOUR:])
        assert late <= 2, f"zone {zone_id}: {late} damper commands in the last four hours"


def test_a_damper_changed_by_hand_is_held_for_the_hold_time():
    def console(house):
        if house.minute == 2 * HOUR:
            house.set_damper_by_hand(2, 60)

    house = run_house(hot_rooms(), 5 * HOUR, on_minute=console)

    changed = 2 * HOUR + 1  # the first status showing it
    held = house.history[changed:changed + HOUR - 1]
    assert all(2 not in r.dampers_sent for r in held)
    assert any(2 in r.dampers_sent for r in house.history[changed + HOUR:])
    assert_no_hunting(house)


def test_a_set_point_changed_by_hand_is_held_and_becomes_the_baseline():
    """Raised by hand to 27 on a hot afternoon: the rooms warm up and a move
    down falls due within the hour, but the hold keeps room control off the
    set-point until the hour is up."""
    def console(house):
        if house.minute == 2 * HOUR:
            house.set_setpoint_by_hand(27)

    house = run_house(hot_rooms(), 6 * HOUR, on_minute=console)

    changed = 2 * HOUR + 1
    held = house.history[changed:changed + HOUR - 1]
    assert house.runner.baseline == 27
    assert any(r.dampers[z] >= 100 and demand(house, r, z) > CONFIG.short_threshold
               for r in held[-HOUR // 2:] for z in house.rooms), "no move fell due during the hold"
    assert all(r.setpoint_sent is None for r in held)
    later = [r for r in setpoint_moves(house) if r.minute > changed]
    assert later, "room control never moved the set-point after the hold"
    assert all(abs(r.setpoint_sent - 27) <= CONFIG.max_offset for r in later)
    assert_no_hunting(house)


def test_dampers_only_at_the_set_point_limit_leaves_the_rooms_short():
    """With no room to move the set-point, the dampers open fully and the
    rooms stay short: the run ends rather than waiting for a target."""
    from dataclasses import replace

    house = run_house(hot_rooms(), 4 * HOUR, config=replace(CONFIG, max_offset=0))

    last = house.history[-1]
    assert setpoint_moves(house) == []
    assert all(last.dampers[z] == 100 for z in house.rooms)
    assert any(demand(house, last, z) > CONFIG.short_threshold for z in house.rooms)


@pytest.mark.parametrize("scenario", [hot_rooms, one_hot_room])
def test_room_control_sends_nothing_but_dampers_and_the_set_point(scenario):
    """sim_house fails a run on any other command (a zone's or the aircon's
    power, mode or fan speed)."""
    house = run_house(scenario(), 6 * HOUR)

    commands = {name for name, _ in house.client.commands}
    assert commands <= {"set_damp", "set_setpoint"}


# #93: a mild night with two zones open. The rooms run cooler than the
# set-point (return air reads 2 °C warmer than them), so at the starting point
# both are below target, their dampers close, and the airflow floor holds one
# open: that room gets most of the air and runs about 1 °C cool.

NIGHT_BASELINE = 24


def night_rooms(spill_room=False):
    rooms = [Room(1, "Room A", 23.0, 23.0), Room(2, "Room B", 23.0, 23.0)]
    if spill_room:
        rooms.append(Room(3, "Room C", None, 23.0, damper=30))  # no room sensor
    return rooms


def run_night(rooms, minutes=8 * HOUR, **kwargs):
    return run_house(rooms, minutes, setpoint=NIGHT_BASELINE, outside=lambda minute: 26.0,
                     return_offset=2.0, **kwargs)


def lifts(house):
    return [r for r in setpoint_moves(house) if r.setpoint_sent > r.setpoint >= NIGHT_BASELINE]


def assert_lifts_then_settles(house):
    """The set-point lifts past the starting point, the rooms the floor
    overcooled warm back to within the short threshold of their targets, and
    the set-point settles."""
    first = lifts(house)
    assert first, "the set-point never lifted"
    before = house.history[first[0].minute - 1]
    assert min(demand(house, before, z) for z in (1, 2)) <= -0.9, "no room was overcooled before the lift"
    assert_comfortable_from(house, 4 * HOUR, cooler=CONFIG.short_threshold)
    assert house.history[-1].setpoint > NIGHT_BASELINE
    assert_settled_from(house, 4 * HOUR)
    assert_vents_first(house)
    assert_step_rules(house, baseline=NIGHT_BASELINE)
    assert_move_back_only_when_satisfied(house, baseline=NIGHT_BASELINE)
    assert_no_hunting(house)


def test_a_two_zone_night_lifts_the_set_point_and_the_floor_room_warms_back():
    house = run_night(night_rooms())

    assert lifts(house), "the set-point never lifted"
    first = lifts(house)[0]
    held = max((1, 2), key=lambda z: first.dampers[z])
    assert first.dampers[held] > NEAR_MINIMUM, "the floor held no zone open"
    assert_lifts_then_settles(house)


def test_a_two_zone_night_with_a_spill_zone_opens_it_first_and_lifts():
    """Room C has no room sensor and is the spill zone: the floor opens it,
    not a room, and gives it back its own damper once the rooms open up."""
    house = run_night(night_rooms(spill_room=True), spill_zone=3)

    after = [{**r.dampers, **r.dampers_sent} for r in house.history]  # once the tick's sends land
    opened = [d for d in after if d[3] > 30]
    assert opened, "the floor never opened the spill zone"
    assert all(d[1] <= 30 and d[2] <= 30 for d in opened), "the floor opened a room with the spill zone open"
    assert house.history[-1].dampers[3] == 30
    assert_lifts_then_settles(house)


def test_switching_off_after_a_lift_restores_the_starting_point():
    house = run_night(night_rooms(), minutes=0)
    while not lifts(house):
        assert house.minute < 4 * HOUR, "the set-point never lifted"
        house.step()

    house.runner.set_enabled(False)
    house.step()

    assert house.history[-1].setpoint_sent == NIGHT_BASELINE


# #100: a night two degrees below the starting point, after a room went short
# in the evening. Room A sits at its target with its damper part open; Rooms B
# and C run cold at the lowest setting; the hall has no room sensor. The
# aircon runs gently (a smaller output than the hot afternoons) and its return
# air reads 3 °C warmer than the rooms. These temperatures are where the house
# settles at 22 with 26 °C outside, so with the load flat nothing drifts.

COLD_NIGHT_START = 24


def cold_night(outside, minutes=10 * HOUR):
    rooms = [
        Room(1, "Room A", 22.0, 22.1, leak=0.008, damper=50),
        Room(2, "Room B", 22.0, 21.3, leak=0.004, damper=30),
        Room(3, "Room C", 22.0, 19.7, leak=0.003, damper=30),
        Room(4, "Hall", None, 20.8, leak=0.006, damper=50),
    ]
    started = time.perf_counter()
    house = House(rooms, setpoint=COLD_NIGHT_START - 2, outside=outside, return_offset=3.0,
                  min_output=0.02, max_output=0.1)
    house.runner.baseline = COLD_NIGHT_START  # kept from before the evening's moves, as across a restart
    house.run(minutes)
    assert time.perf_counter() - started < 1.0
    return house


def test_a_night_with_the_load_falling_steps_back_towards_the_start():
    """Outside falls half a degree an hour: the cold rooms get colder while
    Room A, within the short threshold of its target, keeps #76's move back
    from firing. The relaxed move back steps the set-point up."""
    house = cold_night(lambda minute: 26.0 - 0.5 * minute / HOUR)

    steps = relaxed_steps(house)
    assert steps, "no relaxed_return step"
    first = steps[0]
    assert (first.setpoint, first.setpoint_sent) == (COLD_NIGHT_START - 2, COLD_NIGHT_START - 1)
    assert demand(house, first, 1) >= -CONFIG.short_threshold, "#76's move back alone could have fired"
    assert all(r.setpoint_sent > r.setpoint for r in setpoint_moves(house)), "the set-point moved down"
    assert house.history[-1].setpoint > COLD_NIGHT_START - 2
    assert_step_rules(house, baseline=COLD_NIGHT_START)
    assert_move_back_only_when_satisfied(house, baseline=COLD_NIGHT_START)
    assert_no_hunting(house)


def test_a_night_with_the_load_flat_takes_no_relaxed_step():
    """The same night with 26 °C outside all night: Room A at its target and
    two rooms cold, as on a settled hot afternoon, but nothing getting colder."""
    house = cold_night(lambda minute: 26.0)

    assert_no_relaxed_return(house)
    assert setpoint_moves(house) == []
