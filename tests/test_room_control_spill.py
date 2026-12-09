"""Issue #93: a spill zone for the airflow floor, and a set-point lift past the
starting point while the floor overcools.

Zones, sensors and temperatures here are made up.

AC1 "a spill zone can be chosen in the tuning settings, with help text; none keeps today's behaviour"
    -> unit (test_options_flow.py: the form's field, saving, reopening, help text). "None" keeps today's
       behaviour: every existing floor test runs with no spill zone
AC2 "the floor opens the spill zone first when it is on, and falls back as today when it is off"
    -> unit (tick: controlled and uncontrolled spill zones) + unit (runner: sends, zone off, manual change)
AC3 "every controlled room at or below target and the floor adding opening: the set-point lifts one step
    per satisfied time, up to the furthest-move limit, guarded by 80% headroom" -> unit (supervise)
AC4 "a room going short brings the set-point back down under the existing rule" -> unit (supervise)
AC5 "switching off still restores the starting point" -> closed loop (test_room_control_closed_loop.py)
AC6 "simulated two-zone night with the floor active" -> closed loop (test_room_control_closed_loop.py)
AC7 "docs/room-control.md updated, including the new reason" -> no test (docs)
Decision "the move back towards the starting point keeps #76's margin" -> unit (locks in: below the
    baseline, the lift's conditions alone don't move it)
"""
from dataclasses import replace
from types import SimpleNamespace

import pytest
from airtouch2.protocol.at2plus.enums import GroupPower
from test_room_control_runner import (
    ROOM_A,
    ROOM_B,
    Clock,
    FakeAircon,
    FakeClient,
    FakeGroup,
    FakeHass,
    FakeStates,
    _restored_with,
    damper_sends,
    echo,
    report_status,
    set_damper,
)

from custom_components.airtouch2plus import switch as switch_platform
from custom_components.airtouch2plus.room_control import (
    Aircon,
    Config,
    Mode,
    Reason,
    Recommendation,
    SetpointState,
    Settings,
    Snapshot,
    Zone,
    ZoneSettings,
    ZoneState,
    supervise,
    tick,
)
from custom_components.airtouch2plus.room_control_runner import RoomControlRunner

CONFIG = Config()
COOL_ON = Aircon(on=True, connected=True, mode=Mode.COOL)
HEAT_ON = Aircon(on=True, connected=True, mode=Mode.HEAT)
LOW = 30  # the lowest damper setting
SATISFIED_TIME = CONFIG.satisfied_time
SHORT_TIME = CONFIG.short_time
HEADROOM = 80  # room_control.HEADROOM, the value docs/room-control.md documents


def zone(zone_id, damper, temperature, target=22.0, now=0.0):
    return Zone(zone_id=zone_id, on=True, damper=damper, temperature=temperature, reported_at=now, target=target)


def snap(*zones, now=0.0, aircon=COOL_ON, other_dampers=(), **spill):
    """`spill` sets spill_zone and spill_damper; none by default."""
    return Snapshot(now=now, aircon=aircon, zones=tuple(zones), other_dampers=other_dampers, **spill)


# AC2: the floor opens the spill zone first


def test_the_floor_opens_a_controlled_spill_zone_before_a_warmer_room():
    # 30 + 30 = 60. Zone 1 is the warmer room, so without a spill zone the
    # floor would open it; zone 2 is the spill zone, so it opens zone 2.
    recs, state = tick(snap(zone(1, LOW, 22.3), zone(2, LOW, 20.0), spill_zone=2), {}, CONFIG)

    assert recs[2] == Recommendation(2, 70, Reason.AIRFLOW_FLOOR)
    assert recs[1].damper is None


def test_the_floor_opens_an_uncontrolled_spill_zone_before_any_room():
    recs, state = tick(snap(zone(1, LOW, 22.3), zone(2, LOW, 20.0), spill_zone=3, spill_damper=LOW), {}, CONFIG)

    assert recs[3] == Recommendation(3, 40, Reason.AIRFLOW_FLOOR)
    assert recs[1].damper is None and recs[2].damper is None
    assert state[3].spill_base == LOW


def test_a_fully_open_spill_zone_leaves_the_rest_to_the_usual_rule():
    # Floor 150: the spill zone opens fully (30 -> 100), then the room makes up the rest.
    config = replace(CONFIG, airflow_floor=150)
    recs, _ = tick(snap(zone(1, LOW, 20.0), spill_zone=3, spill_damper=LOW), {}, config)

    assert recs[3].damper == 100
    assert recs[1] == Recommendation(1, 50, Reason.AIRFLOW_FLOOR)


def test_an_uncontrolled_spill_zone_goes_back_to_its_own_damper():
    """Its own damper was 50; the floor holds it at 60. Another zone opens and
    the floor needs nothing: it goes back to 50, not to the lowest setting.
    Its own damper is kept until the zone reports it: the send may not go
    (switch off) or may not take."""
    state = {3: ZoneState(spill_base=50)}
    recs, after = tick(snap(zone(1, LOW, 20.0), other_dampers=(100,), spill_zone=3, spill_damper=60), state, CONFIG)

    assert recs[3].damper == 50
    assert after[3].spill_base == 50

    recs, after = tick(snap(zone(1, LOW, 20.0), other_dampers=(100,), spill_zone=3, spill_damper=50), after, CONFIG)

    assert 3 not in recs
    assert after[3].spill_base is None


def test_an_uncontrolled_spill_zone_the_floor_does_not_need_is_left_alone():
    recs, after = tick(snap(zone(1, LOW, 20.0), other_dampers=(100,), spill_zone=3, spill_damper=60), {}, CONFIG)

    assert 3 not in recs
    assert after[3].spill_base is None


def test_while_the_aircon_is_off_the_spill_zone_is_left_alone():
    off = Aircon(on=False, connected=True, mode=Mode.COOL)
    state = {3: ZoneState(spill_base=50)}
    recs, after = tick(snap(zone(1, LOW, 20.0), aircon=off, spill_zone=3, spill_damper=60), state, CONFIG)

    assert 3 not in recs
    assert after[3].spill_base == 50


# AC3: the lift


def supervise_for(zones_at, *, seconds, setpoint, baseline, aircon=COOL_ON, other_dampers=(), apply=True,
                  state=None, start=0.0):
    """Tick once a minute; with `apply` a recommended set-point becomes the
    next tick's set-point. Returns ([(now, recommendation)], set-point, state)."""
    state = SetpointState() if state is None else state
    out = []
    for i in range(int(seconds // 60) + 1):
        now = start + i * 60.0
        rec, state = supervise(snap(*zones_at(now), now=now, aircon=aircon, other_dampers=other_dampers),
                               setpoint, baseline, state, CONFIG)
        out.append((now, rec))
        if apply and rec.setpoint is not None:
            setpoint = rec.setpoint
    return out, setpoint, state


def moves(out):
    return [(now, rec.setpoint, rec.reason) for now, rec in out if rec.setpoint is not None]


def overcooled(now):
    """Two rooms, cool mode, target 22. Zone 1 is just below its target at
    the lowest setting, within the short threshold, so the move back's margin
    doesn't hold. The floor holds zone 2 open at 70 (30 + 70 = 100), and it
    runs 1 °C cool."""
    return [zone(1, LOW, 21.8, now=now), zone(2, 70, 21.0, now=now)]


def test_the_set_point_lifts_a_step_per_satisfied_time_up_to_the_limit():
    out, final, _ = supervise_for(overcooled, seconds=SATISFIED_TIME * 5, setpoint=24, baseline=24)

    assert moves(out) == [
        (SATISFIED_TIME, 25, Reason.SPILL_LIFT),
        (SATISFIED_TIME * 2, 26, Reason.SPILL_LIFT),
        (SATISFIED_TIME * 3, 27, Reason.SPILL_LIFT),
    ]
    assert final == 24 + CONFIG.max_offset
    assert out[-1][1].reason is Reason.AT_LIMIT


def test_the_lift_waits_the_satisfied_time():
    out, _, _ = supervise_for(overcooled, seconds=SATISFIED_TIME - 60, setpoint=24, baseline=24)

    assert moves(out) == []
    assert out[-1][1].reason is Reason.HOLDING


def test_the_lift_waits_a_full_satisfied_time_of_its_own_conditions():
    """Every room more than the short threshold cool, with the floor adding
    nothing, until 5 minutes before the satisfied time: the strict satisfied
    rule's timer runs. Then the lift's conditions: the lift waits a full
    satisfied time from when they started, not the satisfied rule's."""
    start = SATISFIED_TIME - 5 * 60
    out = run_phases(strictly_satisfied, overcooled, start=start, setpoint=24)

    assert moves(out) == [(start + SATISFIED_TIME, 25, Reason.SPILL_LIFT)]


def strictly_satisfied(now):
    """Every room more than the short threshold cool at the lowest setting,
    and the floor adding nothing: the satisfied rule's conditions. Returns
    (zones, other dampers)."""
    return [zone(1, LOW, 21.0, now=now), zone(2, LOW, 21.0, now=now)], (100,)


def satisfied_and_lifting(now):
    """The satisfied rule's conditions and the lift's at once: zone 2 runs
    1 °C cool at 70, the opening the floor needs (30 + 70 = 100)."""
    return [zone(1, LOW, 21.0, now=now), zone(2, 70, 21.0, now=now)], ()


def run_phases(first, then, *, start, setpoint, baseline=24):
    """`first` until `start`, then `then`, for a satisfied time more, once a
    minute; a recommended set-point becomes the next tick's."""
    state, out = SetpointState(), []
    for i in range(int((start + SATISFIED_TIME) // 60) + 1):
        now = i * 60.0
        at = first(now) if now < start else then(now)
        zones, other_dampers = at if isinstance(at, tuple) else (at, ())
        rec, state = supervise(snap(*zones, now=now, other_dampers=other_dampers), setpoint, baseline, state, CONFIG)
        out.append((now, rec))
        setpoint = rec.setpoint or setpoint
    return out


def test_after_the_lift_s_conditions_the_move_back_waits_a_full_satisfied_time():
    """Lifted to 25. The lift's conditions for most of the satisfied time,
    then the satisfied rule's: the move back waits a full satisfied time from
    when they started."""
    start = SATISFIED_TIME - 5 * 60
    out = run_phases(overcooled, strictly_satisfied, start=start, setpoint=25)

    assert moves(out) == [(start + SATISFIED_TIME, 24, Reason.SATISFIED)]


def test_while_the_lift_s_conditions_hold_the_lift_wins():
    """Lifted to 25, with the satisfied rule's conditions throughout. The
    lift's start 5 minutes before the satisfied rule is due: no move back
    meanwhile, and the lift comes a satisfied time after they started."""
    start = SATISFIED_TIME - 5 * 60
    out = run_phases(strictly_satisfied, satisfied_and_lifting, start=start, setpoint=25)

    assert moves(out) == [(start + SATISFIED_TIME, 26, Reason.SPILL_LIFT)]


def test_heat_lifts_the_set_point_down():
    def zones(now):
        return [zone(1, LOW, 22.2, target=22.0, now=now), zone(2, 70, 23.0, target=22.0, now=now)]

    out, _, _ = supervise_for(zones, seconds=SATISFIED_TIME * 2, setpoint=21, baseline=21, aircon=HEAT_ON)

    assert moves(out) == [(SATISFIED_TIME, 20, Reason.SPILL_LIFT), (SATISFIED_TIME * 2, 19, Reason.SPILL_LIFT)]


def test_the_lift_never_leaves_the_aircon_range():
    out, final, _ = supervise_for(overcooled, seconds=SATISFIED_TIME * 4, setpoint=34, baseline=34)

    assert final == 35  # baseline + 3 would be 37
    assert out[-1][1].reason is Reason.AT_LIMIT


@pytest.mark.parametrize("temperature", [22.0, 21.9])
def test_a_room_at_its_target_still_allows_the_lift(temperature):
    def zones(now):
        return [zone(1, LOW, temperature, now=now), zone(2, 70, 21.0, now=now)]

    out, _, _ = supervise_for(zones, seconds=SATISFIED_TIME, setpoint=24, baseline=24)

    assert moves(out) == [(SATISFIED_TIME, 25, Reason.SPILL_LIFT)]


def test_a_room_above_its_target_stops_the_lift():
    # In the deadband, but above the target.
    def zones(now):
        return [zone(1, LOW, 22.1, now=now), zone(2, 70, 21.0, now=now)]

    out, _, _ = supervise_for(zones, seconds=SATISFIED_TIME * 3, setpoint=24, baseline=24)

    assert moves(out) == []


@pytest.mark.parametrize(
    "dampers, other_dampers",
    [
        ((100,), ()),  # one zone on: the floor holds it fully open
        ((15, HEADROOM + 5), ()),  # zone 1 set to 15 by hand: the floor holds zone 2 at 85
        ((HEADROOM + 5,), (15,)),  # an uncontrolled zone at 15: the floor holds the room at 85
    ],
)
def test_a_damper_past_the_headroom_stops_the_lift(dampers, other_dampers):
    """The headroom guard: with a damper past 80%, the room has too little
    room to open for the warmer air."""
    assert sum(dampers) + sum(other_dampers) < CONFIG.airflow_floor + CONFIG.step  # the floor adds opening

    def zones(now):
        return [zone(z, damper, 21.8, now=now) for z, damper in enumerate(dampers, 1)]

    out, _, _ = supervise_for(zones, seconds=SATISFIED_TIME * 3, setpoint=24, baseline=24,
                              other_dampers=other_dampers)

    assert [m for m in moves(out) if m[2] is Reason.SPILL_LIFT] == []


def test_a_damper_at_the_headroom_allows_the_lift():
    # 20 (uncontrolled) + 80 = 100: the floor holds the room at exactly 80.
    def zones(now):
        return [zone(1, HEADROOM, 21.8, now=now)]

    out, _, _ = supervise_for(zones, seconds=SATISFIED_TIME, setpoint=24, baseline=24, other_dampers=(20,))

    assert moves(out) == [(SATISFIED_TIME, 25, Reason.SPILL_LIFT)]


@pytest.mark.parametrize(
    "dampers, other_dampers",
    [
        ((LOW, 75), ()),  # 105: one step over the floor
        ((LOW, LOW), (100,)),  # another zone is open
    ],
)
def test_without_the_floor_adding_opening_there_is_no_lift(dampers, other_dampers):
    def zones(now):
        return [zone(z, damper, 21.8, now=now) for z, damper in enumerate(dampers, 1)]

    out, _, _ = supervise_for(zones, seconds=SATISFIED_TIME * 3, setpoint=24, baseline=24,
                              other_dampers=other_dampers)

    assert moves(out) == []


def test_the_uncontrolled_spill_zone_counts_towards_the_floor():
    # 30 + 30 + 60 = 120 with the spill zone: the floor needs nothing.
    def zones(now):
        return [zone(1, LOW, 21.8, now=now), zone(2, LOW, 21.8, now=now)]

    rec = None
    state = SetpointState()
    for i in range(int(SATISFIED_TIME // 60) + 1):
        now = i * 60.0
        rec, state = supervise(snap(*zones(now), now=now, spill_zone=3, spill_damper=60), 24, 24, state, CONFIG)

    assert rec.setpoint is None


def test_below_the_baseline_the_lift_rule_alone_does_not_move_it_back():
    """Locks in the decision on #93: the move back towards the starting point
    keeps #76's margin. Zone 1 is within the short threshold of its target."""
    out, _, _ = supervise_for(overcooled, seconds=SATISFIED_TIME * 3, setpoint=23, baseline=24)

    assert moves(out) == []
    assert out[-1][1].reason is Reason.HOLDING


# AC4: a room going short brings it back down


def test_a_short_room_brings_a_lifted_set_point_back_down():
    lifted, setpoint, state = supervise_for(overcooled, seconds=SATISFIED_TIME, setpoint=24, baseline=24)
    assert setpoint == 25

    def short(now):
        return [zone(1, 100, 22.6, now=now), zone(2, 70, 21.0, now=now)]

    # The lift restarted the short timers: the short time runs from it.
    out, final, _ = supervise_for(short, seconds=SHORT_TIME, setpoint=setpoint, baseline=24, state=state,
                                  start=SATISFIED_TIME + 60)

    assert moves(out) == [(SATISFIED_TIME + SHORT_TIME, 24, Reason.ROOM_SHORT)]
    assert final == 24


# AC2 through the runner


SPILL = 2


def spill_system(spill_power=GroupPower.ON, spill_zone=SPILL, manual_hold=3600.0, spill_damp=LOW,
                 saved=None, switch="on", hall_sensor=None):
    """Zone 1 (Room A) is controlled, at its target and the lowest setting.
    Zone 2 is the spill zone, with no room sensor, at 30. Zone 3 has no room
    sensor either, at 20. 30 + 30 + 20 = 80: under the floor.

    With `saved`, Home Assistant has restarted or reloaded the entry: the
    switch comes back as `switch`, with the restore data it saved. With
    `hall_sensor`, zone 2 is controlled too, at its target."""
    clock = Clock()
    client = FakeClient()
    FakeAircon(client)
    FakeGroup(client, 1, "Room A", damp=LOW)
    FakeGroup(client, SPILL, "Hall", damp=spill_damp, power=spill_power)
    FakeGroup(client, 3, "Laundry", damp=20)
    states = FakeStates(clock)
    states.set(ROOM_A, 22.0)
    zones = {1: ZoneSettings(sensor=ROOM_A, target=22.0)}
    if hall_sensor is not None:
        states.set(hall_sensor, 22.0)
        zones[SPILL] = ZoneSettings(sensor=hall_sensor, target=22.0)
    settings = Settings(zones=zones, spill_zone=spill_zone, manual_hold=manual_hold)
    runner = RoomControlRunner(FakeHass(states), client, settings, clock=clock)
    room_control = switch_platform.RoomControlSwitch(runner)
    if saved is None:
        runner.set_enabled(True)
    else:
        _restored_with(room_control, switch, saved)
    sys = SimpleNamespace(clock=clock, client=client, states=states, runner=runner, switch=room_control)
    report_status(sys)
    return sys


def tick_after(sys, seconds=60):
    sys.clock.now += seconds
    sys.states.set(ROOM_A, 22.0)
    sys.runner.tick()


def test_the_runner_opens_the_spill_zone_and_leaves_the_room():
    sys = spill_system()
    tick_after(sys)

    assert damper_sends(sys, SPILL) == [50]
    assert damper_sends(sys, 1) == []


def test_with_no_spill_zone_the_runner_opens_the_room_as_before():
    sys = spill_system(spill_zone=None)
    tick_after(sys)

    assert damper_sends(sys, SPILL) == []
    assert damper_sends(sys, 1) == [50]


def test_with_the_spill_zone_off_the_runner_opens_the_room_as_before():
    # 30 + 20 = 50 with the spill zone off: the floor opens zone 1 to 80.
    sys = spill_system(spill_power=GroupPower.OFF)
    tick_after(sys)

    assert damper_sends(sys, SPILL) == []
    assert damper_sends(sys, 1) == [80]


def test_the_runner_sends_nothing_to_the_spill_zone_with_the_switch_off():
    sys = spill_system()
    sys.runner.set_enabled(False)
    tick_after(sys)

    assert sys.client.commands == []


def test_the_spill_zone_gets_its_own_damper_back_when_the_floor_no_longer_needs_it():
    sys = spill_system()
    tick_after(sys)
    echo(sys)
    tick_after(sys)
    set_damper(sys, 3, 100)  # the laundry opened by hand: the floor needs nothing
    tick_after(sys)

    assert damper_sends(sys, SPILL) == [50, LOW]


def open_the_spill_zone(sys):
    """The floor opens the spill zone from 30 to 50, and the controller echoes it."""
    tick_after(sys)
    echo(sys)
    tick_after(sys)
    assert damper_sends(sys, SPILL) == [50]


def test_a_spill_zone_changed_by_hand_is_held():
    sys = spill_system()
    open_the_spill_zone(sys)
    set_damper(sys, SPILL, 60)
    tick_after(sys)
    set_damper(sys, 3, 100)  # the floor needs nothing: without the hold it would go back to 30
    tick_after(sys, seconds=sys.runner.settings.manual_hold / 2)

    assert damper_sends(sys, SPILL) == [50]


@pytest.mark.parametrize("enabled", [True, False], ids=["switch_on", "switch_off"])
def test_a_damper_set_by_hand_becomes_the_spill_zones_own(enabled):
    """Set by hand to 60 while the floor held it at 50. With no hold, the
    floor needs nothing at 30 + 60 + 20, and when the laundry opens it isn't
    sent back to 30."""
    sys = spill_system(manual_hold=0.0)
    open_the_spill_zone(sys)
    sys.runner.set_enabled(enabled)
    set_damper(sys, SPILL, 60)
    tick_after(sys)
    sys.runner.set_enabled(True)
    tick_after(sys)
    set_damper(sys, 3, 100)
    tick_after(sys)

    assert damper_sends(sys, SPILL) == [50]


def test_the_spill_zone_keeps_its_own_damper_while_it_is_off():
    """Turned off and on while the floor holds it at 50: it still goes back
    to its own 30 once the floor no longer needs it."""
    sys = spill_system()
    open_the_spill_zone(sys)
    group = sys.client.groups_by_id[SPILL]
    group.status = SimpleNamespace(**{**vars(group.status), "power": GroupPower.OFF})
    tick_after(sys)
    group.status = SimpleNamespace(**{**vars(group.status), "power": GroupPower.ON})
    set_damper(sys, 3, 100)
    tick_after(sys)

    assert damper_sends(sys, SPILL) == [50, LOW]


def test_a_spill_zone_set_back_by_hand_gets_no_damper_within_the_hold():
    """The floor opens it to 50, and it is set back to 30 by hand. The floor
    still needs opening (30 + 30 + 20 = 80): within the manual hold the room
    opens instead, and the spill zone is sent nothing."""
    sys = spill_system()
    open_the_spill_zone(sys)
    set_damper(sys, SPILL, LOW)
    tick_after(sys)
    tick_after(sys, seconds=sys.runner.settings.manual_hold / 2)

    assert damper_sends(sys, SPILL) == [50]
    assert damper_sends(sys, 1) == [50]


# The spill zone's own damper across a restart or a reload. A reload (saving
# any setting other than a zone target) takes the same path: the switch is
# added again with the restore data it saved.


def saved_with_the_spill_zone_open():
    """The floor holds the spill zone at 50 over its own 30. Returns what the
    switch saves."""
    sys = spill_system()
    open_the_spill_zone(sys)
    return sys.switch.extra_restore_state_data.as_dict()


SAVED_SPILL = [{"zone": SPILL, "own": LOW, "open": [50]}]


def test_the_switch_saves_the_spill_zones_own_damper():
    assert saved_with_the_spill_zone_open()["spill"] == SAVED_SPILL


def test_after_a_restart_or_reload_the_spill_zone_still_gets_its_own_damper_back():
    sys = spill_system(spill_damp=50, saved=saved_with_the_spill_zone_open())
    tick_after(sys)
    set_damper(sys, 3, 100)  # the floor needs nothing
    tick_after(sys)

    assert damper_sends(sys, SPILL) == [LOW]


def test_reload_after_reload_keeps_the_spill_zones_own_damper():
    saved = saved_with_the_spill_zone_open()
    for _ in range(3):
        sys = spill_system(spill_damp=50, saved=saved)
        tick_after(sys)
        saved = sys.switch.extra_restore_state_data.as_dict()
    set_damper(sys, 3, 100)
    tick_after(sys)

    assert saved["spill"] == SAVED_SPILL
    assert damper_sends(sys, SPILL) == [LOW]


@pytest.mark.parametrize("spill_zone", [SPILL, None], ids=["still_the_spill_zone", "no_longer"])
def test_a_spill_zone_changed_while_home_assistant_was_down_keeps_its_new_damper(spill_zone):
    sys = spill_system(spill_zone=spill_zone, spill_damp=60, saved=saved_with_the_spill_zone_open())
    tick_after(sys)
    set_damper(sys, 3, 100)
    tick_after(sys)

    assert damper_sends(sys, SPILL) == []


def test_a_floor_send_that_lands_while_home_assistant_is_down_still_counts():
    """The floor sends 50 to the spill zone; Home Assistant stops before the
    echo, and the zone reports 50 after the restart. Its own damper is still
    30, so it goes back once the floor no longer needs it."""
    before = spill_system()
    tick_after(before)  # 50 sent, not echoed
    saved = before.switch.extra_restore_state_data.as_dict()
    assert saved["spill"] == [{"zone": SPILL, "own": LOW, "open": [LOW, 50]}]

    sys = spill_system(spill_damp=50, saved=saved)
    tick_after(sys)
    set_damper(sys, 3, 100)
    tick_after(sys)

    assert damper_sends(sys, SPILL) == [LOW]


@pytest.mark.parametrize("spill_zone", [SPILL, None], ids=["still_the_spill_zone", "no_longer"])
def test_a_spill_zone_now_controlled_is_left_to_room_control(spill_zone):
    """A room sensor was mapped to the former spill zone: room control
    drives its damper now, and nothing of the saved own damper is kept."""
    sys = spill_system(spill_zone=spill_zone, spill_damp=50, saved=saved_with_the_spill_zone_open(),
                       hall_sensor=ROOM_B)

    assert sys.switch.extra_restore_state_data.as_dict()["spill"] == []


@pytest.mark.parametrize("spill_zone", [None, 3], ids=["no_spill_zone", "another_spill_zone"])
def test_a_former_spill_zone_goes_back_to_its_own_damper_once(spill_zone):
    sys = spill_system(spill_zone=spill_zone, spill_damp=50, saved=saved_with_the_spill_zone_open())
    tick_after(sys)
    echo(sys)
    tick_after(sys)
    tick_after(sys)

    assert damper_sends(sys, SPILL) == [LOW]
    # Done with: no longer saved. (The laundry, a new spill zone, is.)
    assert SPILL not in [record["zone"] for record in sys.switch.extra_restore_state_data.as_dict()["spill"]]


def test_a_former_spill_zone_waits_for_the_switch_and_stays_saved():
    sys = spill_system(spill_zone=None, spill_damp=50, saved=saved_with_the_spill_zone_open(), switch="off")
    tick_after(sys)

    assert damper_sends(sys, SPILL) == []
    assert sys.switch.extra_restore_state_data.as_dict()["spill"] == SAVED_SPILL

    sys.runner.set_enabled(True)
    tick_after(sys)

    assert damper_sends(sys, SPILL) == [LOW]


def set_power(sys, zone_id, power):
    group = sys.client.groups_by_id[zone_id]
    group.status = SimpleNamespace(**{**vars(group.status), "power": power})


def test_a_former_spill_zone_waits_while_it_is_off():
    sys = spill_system(spill_zone=None, spill_power=GroupPower.OFF, spill_damp=50,
                       saved=saved_with_the_spill_zone_open())
    tick_after(sys)
    tick_after(sys)

    assert damper_sends(sys, SPILL) == []

    set_power(sys, SPILL, GroupPower.ON)
    tick_after(sys)

    assert damper_sends(sys, SPILL) == [LOW]


def test_a_former_spill_zone_return_that_did_not_take_is_sent_again():
    """Sent 30; the zone's next status still shows 50 (#71): it is sent again."""
    sys = spill_system(spill_zone=None, spill_damp=50, saved=saved_with_the_spill_zone_open())
    tick_after(sys)
    report_status(sys)  # a fresh status, still at 50
    tick_after(sys)

    assert damper_sends(sys, SPILL) == [LOW, LOW]


def test_restored_with_the_switch_off_the_spill_zone_waits_for_the_switch():
    """Restored with the switch off, the floor holding the spill zone at 50
    over its own 30. The floor stops needing it while the switch is off:
    nothing is sent, and its own damper is kept, then sent once it is on."""
    sys = spill_system(spill_damp=50, saved=saved_with_the_spill_zone_open(), switch="off")
    set_damper(sys, 3, 100)
    tick_after(sys)
    tick_after(sys)

    assert damper_sends(sys, SPILL) == []
    assert sys.switch.extra_restore_state_data.as_dict()["spill"] == SAVED_SPILL

    sys.runner.set_enabled(True)
    tick_after(sys)

    assert damper_sends(sys, SPILL) == [LOW]


def test_switched_off_while_the_floor_holds_it_the_spill_zone_keeps_its_own_damper():
    sys = spill_system()
    open_the_spill_zone(sys)
    sys.runner.set_enabled(False)
    set_damper(sys, 3, 100)
    tick_after(sys)
    tick_after(sys)

    assert damper_sends(sys, SPILL) == [50]
    assert sys.switch.extra_restore_state_data.as_dict()["spill"] == SAVED_SPILL

    sys.runner.set_enabled(True)
    tick_after(sys)

    assert damper_sends(sys, SPILL) == [50, LOW]


def test_a_spill_zone_return_that_did_not_take_is_sent_again():
    """Sent its own 30; its next status still shows 50 (#71). It keeps its
    own damper until it reports it, so 30 is sent again."""
    sys = spill_system()
    open_the_spill_zone(sys)
    set_damper(sys, 3, 100)
    tick_after(sys)
    report_status(sys)  # a fresh status, still at 50
    tick_after(sys)

    assert damper_sends(sys, SPILL) == [50, LOW, LOW]


@pytest.mark.parametrize("switch", ["on", "off"])
def test_a_former_spill_zone_changed_by_hand_is_left_alone(switch):
    sys = spill_system(spill_zone=None, spill_damp=50, saved=saved_with_the_spill_zone_open(), switch=switch)
    set_damper(sys, SPILL, 70)
    tick_after(sys)
    sys.runner.set_enabled(True)
    tick_after(sys, seconds=sys.runner.settings.manual_hold + 60)

    assert damper_sends(sys, SPILL) == []


@pytest.mark.parametrize("spill", [
    None, "2", [None], [{"zone": SPILL}], [{"zone": "2", "own": LOW, "open": [50]}],
    [{"zone": SPILL, "own": True, "open": [50]}], [{"zone": SPILL, "own": LOW, "open": 50}],
])
def test_missing_or_bad_saved_spill_data_is_ignored(spill):
    sys = spill_system(spill_damp=50, saved={**saved_with_the_spill_zone_open(), "spill": spill})
    tick_after(sys)
    set_damper(sys, 3, 100)
    tick_after(sys)

    assert damper_sends(sys, SPILL) == []
