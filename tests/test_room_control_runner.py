"""Issue #23: room control runs inside HA in advisory mode (no commands sent).

Zones, sensor entity IDs and temperatures here are made up. The logic itself
is tested in test_room_control.py; these tests cover the HA glue.

AC1 "switch is off on a fresh install, restores its last state" -> unit (switch entity, fake last state)
AC2 "suggested damper updates on a sensor change and on the timer" -> unit (fake event helpers, sensor entity)
AC3 "suggested set-point and status follow the logic, with the reason when paused" -> unit (fake client and states)
AC4 "no command reaches the client, switch on or off" -> unit (fake client records every command method)
AC5 "unloading the entry stops the timer and the listeners" -> unit (async_unload_entry, fake event helpers)
AC6 "existing unique IDs unchanged, new ones listed in CLAUDE.md" -> existing entity tests + unit (new IDs)
AC7 "MANUAL: a day on the real system" -> MANUAL
AC8 "gate passes" -> the gate itself
PM note: a floor-held zone with damper=None shows its current damper and no change -> unit

Issue #24: room control drives the zone dampers when switched on.
AC1 "switch on: one damper command per change, a multiple of 5" -> unit (fake client records commands)
AC2 "switch off: nothing sent" -> unit
AC3 "disconnected, unserved mode or start-up before fresh data: nothing sent, status gives the reason" -> unit
AC4 "a damper change the runner didn't make holds the zone, then control resumes" -> unit (fake clock)
AC5 "a failed send doesn't raise and isn't retried more than once per tick" -> unit (fake send raises)
AC6 "no zone is ever turned on or off" -> unit (every recorded command is set_damp)
AC7 "REVIEW.md states the room control exception" -> no test (docs)
AC8 "MANUAL: dampers move on the real system" -> MANUAL
Maintainer: status reads "active" while the switch is on and nothing is paused -> unit
Review: never send a damper below 5%, even with a zone minimum of 0 -> unit
Review: no resend of a damper still in flight; a failed send is still retried -> unit
Review: the suggestion is the damper that would be sent, switch on or off -> unit

Issue #25: room control moves the aircon set-point when switched on.
AC1 "a recommendation different from the set-point sends one command in whole degrees" -> unit
AC2 "no echo: re-sent on a later tick, at most once per tick; after the limit one WARNING,
    and nothing until the desire changes" -> unit (fake clock, fake send records)
AC3, AC4 (the baseline): replaced by #110
AC5 "nothing is sent while paused or during start-up" -> unit (each pause)
AC6 "MANUAL: on the real system" -> MANUAL
Maintainer: the sent set-point stays the desired value until echoed or the desire changes -> unit
PM: no set-point command while every short room's damper is below 100% -> unit
Coordinator: a late echo, or one after a resend, is not a manual change -> unit

Issue #110: the start, and the set-point with no baseline. The rules themselves: test_room_control_setpoint.py.
"a start: the aircon turns on, the switch turns on, or cooling and heating change" -> unit (start tests)
"a restart, a reload or a reconnect is not a start" -> unit
"when a start counts as a move" -> unit, both modes
"a set-point changed by hand is carried on from after 75 minutes" -> unit, both modes
"switching off leaves the set-point where it is" -> unit
"the limit follows the average target" -> unit (a target change)
"the wait carries on across a restart; old saved data loads" -> unit (restore data)

Issue #86: a <zone> off target sensor for each controlled zone.
AC1 "each zone with a room sensor has one, zones without don't" -> unit (sensor platform setup)
AC2 "room minus target, to 0.1 °C, follows changes to either" -> unit (fake states, update_settings, timer and sensor events)
AC3 "unavailable while the room sensor is unavailable, unknown, not a number or stale; recovers" -> unit
AC4 "unit °C, state_class measurement, no device class" -> unit (entity through the stubs)
AC5 "clearing the sensor removes it, mapping again brings it back with the same ID"
    -> unit (test_room_control_followups.py, setup registry clean-up) + the same unique ID from setup here
AC6 "no existing unique ID changes" -> existing entity tests
AC7 "README, room control guide, CHANGELOG; gate passes" -> no test (docs) + the gate itself

Issue #71 (maintainer's decisions).
Item 2 "a send followed by a fresh status that doesn't match it clears the record; a later
    console change to the sent value then starts a manual hold" -> unit (fake statuses)
Coordinator: a status already in hand when the send went out doesn't clear it -> unit (held send)
#72 "a recommendation that rounds to the current damper reads within_step with
    change_suggested False, switch on or off" -> unit (saved step of 3, read as 5)
"""
import asyncio
import logging
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from airtouch2.protocol.at2plus.enums import AcMode, AcPower, GroupPower
from homeassistant.helpers import restore_state as ha_restore_state

import custom_components.airtouch2plus as integration
from custom_components.airtouch2plus import room_control_runner as runner_module
from custom_components.airtouch2plus import sensor as sensor_platform
from custom_components.airtouch2plus import switch as switch_platform
from custom_components.airtouch2plus.room_control import (
    Config,
    Settings,
    ZoneSettings,
    _lowest,
    config_from_options,
)
from custom_components.airtouch2plus.room_control_runner import RoomControlRunner

AIRCON_DEVICE = {"identifiers": {("airtouch2plus", "at2plus_ac_0")}}
ROOM_A = "sensor.test_room_a_temperature"
ROOM_B = "sensor.test_room_b_temperature"
START = 1_000_000.0


# Fakes


class FakeClient:
    """Every method that would send something records it in `commands`.
    With `fail_sends`, a command raises when awaited, as a lost TCP session does."""

    def __init__(self, connected=True):
        self.connected = connected
        self.commands = []
        self.aircons_by_id = {}
        self.groups_by_id = {}
        self.fail_sends = False
        self._connection_callbacks = []

    async def send(self, message):
        self.commands.append(("send", message))

    async def activate_favourite(self, favourite_id):
        self.commands.append(("activate_favourite", favourite_id))

    def add_connection_callback(self, callback):
        self._connection_callbacks.append(callback)
        return lambda: self._connection_callbacks.remove(callback)

    def set_connected(self, connected):
        self.connected = connected
        for callback in list(self._connection_callbacks):
            callback()


class _Done:
    """A command that completes at once."""

    def __await__(self):
        return iter(())


class _Failed:
    """A command that raises when awaited."""

    def __await__(self):
        raise ConnectionError("AirTouch TCP write failed; command was not retried")
        yield


class _Commands:
    """Command methods record the call itself, so an un-awaited call counts too."""

    COMMANDS = ()

    def __getattr__(self, name):
        if name in self.COMMANDS:
            def command(*args, **kwargs):
                self._client.commands.append((name, args))
                self.calls.append((name, args))
                return _Failed() if self._client.fail_sends else _Done()
            return command
        raise AttributeError(name)


class FakeAircon(_Commands):
    COMMANDS = ("turn_on", "turn_off", "toggle", "set_mode", "set_fan_speed", "set_setpoint")

    def __init__(self, client, power=AcPower.ON, mode=AcMode.COOL, set_point=24.0):
        self._client = client
        self.calls = []
        self.status = SimpleNamespace(id=0, power=power, mode=mode, set_point=set_point)
        client.aircons_by_id[0] = self

    def is_on(self):
        return self.status.power == AcPower.ON

    async def wait_until_ready(self):
        pass


class FakeGroup(_Commands):
    COMMANDS = ("turn_on", "turn_off", "set_damp", "set_turbo")

    def __init__(self, client, group_id, name, damp=50, power=GroupPower.ON):
        self._client = client
        self.calls = []
        self.name = name
        self.status = SimpleNamespace(id=group_id, power=power, damp=damp)
        client.groups_by_id[group_id] = self

    def is_on(self):
        return self.status.power != GroupPower.OFF


class Clock:
    def __init__(self, now=START):
        self.now = now

    def __call__(self):
        return self.now


class FakeStates:
    def __init__(self, clock):
        self._clock = clock
        self._states = {}

    def set(self, entity_id, value, age=0.0):
        when = datetime.fromtimestamp(self._clock.now - age, timezone.utc)
        self._states[entity_id] = SimpleNamespace(
            state=str(value), last_updated=when, last_reported=when)

    def get(self, entity_id):
        return self._states.get(entity_id)


class FakeHass:
    """Runs each task at once, to its end: a fake command never waits."""

    def __init__(self, states):
        self.states = states
        self.tasks = 0

    def async_create_task(self, coro, name=None, eager_start=True):
        self.tasks += 1
        try:
            coro.send(None)
        except StopIteration:
            return
        coro.close()
        raise AssertionError("a task waited on something")


class Tracker:
    """Stands in for HA's event helpers; fires their actions on demand."""

    def __init__(self):
        self.timers = []
        self.state_listeners = []
        self.unsubscribed = []

    def track_time_interval(self, hass, action, interval):
        self.timers.append(action)
        return lambda: self.unsubscribed.append("timer")

    def track_state_change_event(self, hass, entity_ids, action):
        self.state_listeners.append((sorted(entity_ids), action))
        return lambda: self.unsubscribed.append("state")

    def fire_timer(self):
        for action in self.timers:
            action(datetime.now(timezone.utc))

    def fire_state(self, entity_id):
        for entity_ids, action in self.state_listeners:
            if entity_id in entity_ids:
                action(SimpleNamespace(data={"entity_id": entity_id}))


@pytest.fixture
def tracker(monkeypatch):
    tracker = Tracker()
    monkeypatch.setattr(runner_module, "async_track_time_interval", tracker.track_time_interval)
    monkeypatch.setattr(runner_module, "async_track_state_change_event", tracker.track_state_change_event)
    return tracker


def tuned(**values):
    """The gains the dampers in these tests were worked out with, whatever
    the defaults."""
    return Config(**{"kp_cool": 10.0, "ki_cool": 0.02, "kp_heat": 10.0, "ki_heat": 0.02, **values})


def make_system(zones=None, config=None, manual_hold=3600.0, **aircon):
    """Zone 1 (Room A) is controlled; zone 2 (Room B) is on, uncontrolled, at
    100% so the airflow floor stays out of the way unless a test wants it."""
    clock = Clock()
    client = FakeClient()
    FakeAircon(client, **aircon)
    FakeGroup(client, 1, "Room A", damp=50)
    FakeGroup(client, 2, "Room B", damp=100)
    states = FakeStates(clock)
    states.set(ROOM_A, 22.0)
    hass = FakeHass(states)
    settings = Settings(
        config=config or tuned(),
        zones=zones if zones is not None else {1: ZoneSettings(sensor=ROOM_A, target=22.0)},
        manual_hold=manual_hold,
    )
    runner = RoomControlRunner(hass, client, settings, clock=clock)
    return SimpleNamespace(clock=clock, client=client, states=states, hass=hass, runner=runner)


def report_status(sys, aircon=True, groups=True):
    """The controller reports a full status: the library replaces each status
    object, as it does for every status message."""
    if aircon:
        ac = sys.client.aircons_by_id[0]
        ac.status = SimpleNamespace(**vars(ac.status))
    if groups:
        for group in sys.client.groups_by_id.values():
            group.status = SimpleNamespace(**vars(group.status))


def set_damper(sys, zone_id, damp):
    """A zone status with a new damper, from the console, the app or an echo."""
    group = sys.client.groups_by_id[zone_id]
    group.status = SimpleNamespace(**{**vars(group.status), "damp": damp})


def echo(sys):
    """The controller reports each zone at the damper last sent to it."""
    for zone_id, group in sys.client.groups_by_id.items():
        sent = damper_sends(sys, zone_id)
        if sent:
            set_damper(sys, zone_id, sent[-1])


def damper_sends(sys, zone_id):
    return [args[0] for name, args in sys.client.groups_by_id[zone_id].calls if name == "set_damp"]


def make_active(**kwargs):
    """Running, switched on, and a full status has arrived since start-up."""
    sys = make_system(**kwargs)
    sys.runner.start()
    sys.runner.set_enabled(True, start=False)  # already running: not a start (#110)
    report_status(sys)
    return sys


def warm_tick(sys, seconds=60, temperature=25.0):
    """Room A 3 °C over its target in cool mode: it wants more air."""
    sys.clock.now += seconds
    sys.states.set(ROOM_A, temperature)
    sys.runner.tick()


def added(entity):
    """Run async_added_to_hass, recording each state write."""
    writes = []
    entity.async_write_ha_state = lambda: writes.append(entity.native_value)
    asyncio.run(entity.async_added_to_hass())
    return writes


# AC2: the suggested damper updates on a sensor change and on the timer


def test_a_room_sensor_change_updates_its_zone_suggested_damper(tracker):
    sys = make_system()
    sys.runner.start()
    damper = sensor_platform.RoomControlSuggestedDamper(sys.runner, sys.client.groups_by_id[1])
    writes = added(damper)

    sys.clock.now += 60
    sys.states.set(ROOM_A, 25.0)
    tracker.fire_state(ROOM_A)

    assert writes, "the sensor was not told about the new suggestion"
    assert damper.native_value > 50


def test_the_timer_updates_the_suggested_damper(tracker):
    sys = make_system()
    sys.runner.start()
    damper = sensor_platform.RoomControlSuggestedDamper(sys.runner, sys.client.groups_by_id[1])
    writes = added(damper)

    sys.clock.now += 60
    sys.states.set(ROOM_A, 20.0)  # no state event: only the timer sees it
    tracker.fire_timer()

    assert writes
    assert damper.native_value < 50


def test_only_mapped_room_sensors_are_watched(tracker):
    sys = make_system()
    sys.runner.start()

    assert [ids for ids, _ in tracker.state_listeners] == [[ROOM_A]]
    assert len(tracker.timers) == 1


# AC3: the status and the suggested set-point follow the logic


def test_a_stale_room_sensor_pauses_room_control_with_the_reason(tracker):
    sys = make_system()
    sys.runner.set_enabled(True)
    sys.states.set(ROOM_A, 25.0, age=7 * 3600)

    sys.runner.tick()

    status = sensor_platform.RoomControlStatus(sys.runner)
    assert status.native_value == "paused"
    assert status.extra_state_attributes["reason"] == "sensor_stale"
    assert status.extra_state_attributes["zones"]["Room A"]["reason"] == "sensor_stale"


@pytest.mark.parametrize("value", ["unavailable", "unknown", "nan"])
def test_a_room_sensor_that_is_not_a_number_counts_as_stale(tracker, value):
    sys = make_system()
    sys.runner.set_enabled(True)
    sys.states.set(ROOM_A, value)

    sys.runner.tick()

    assert sys.runner.status == "paused"
    assert sys.runner.zones[1].reason.value == "sensor_stale"


def test_a_sensor_reporting_an_unchanged_value_is_not_stale(tracker):
    sys = make_active()
    sys.states.set(ROOM_A, 22.0, age=3600)
    sys.states.get(ROOM_A).last_reported = datetime.fromtimestamp(sys.clock.now, timezone.utc)

    sys.runner.tick()

    assert sys.runner.status == "active"


# Issue #68: a numeric sensor that has been quiet for three hours is still trusted
def test_a_numeric_sensor_quiet_for_three_hours_is_not_stale(tracker):
    sys = make_active()
    sys.states.set(ROOM_A, 22.0, age=3 * 3600)

    sys.runner.tick()

    assert sys.runner.status == "active"


@pytest.mark.parametrize(("mode", "status", "reason"), [
    (AcMode.COOL, "active", None),
    (AcMode.AUTO_COOL, "active", None),
    (AcMode.HEAT, "active", None),
    (AcMode.AUTO_HEAT, "active", None),
    (AcMode.AUTO, "paused", "mode_not_served"),
    (AcMode.DRY, "paused", "mode_not_served"),
    (AcMode.FAN, "paused", "mode_not_served"),
])
def test_the_aircon_mode_decides_whether_room_control_serves(tracker, mode, status, reason):
    sys = make_active(mode=mode)

    sys.runner.tick()

    assert (sys.runner.status, sys.runner.reason and sys.runner.reason.value) == (status, reason)


def test_heat_mode_gives_a_cold_room_more_air(tracker):
    sys = make_system(mode=AcMode.AUTO_HEAT)
    sys.states.set(ROOM_A, 19.0)

    sys.runner.tick()

    assert sys.runner.zones[1].suggested > 50


def test_a_lost_connection_pauses_room_control(tracker):
    sys = make_system()
    sys.client.connected = False

    sys.runner.set_enabled(True)

    assert (sys.runner.status, sys.runner.reason.value) == ("paused", "disconnected")


def test_an_unapplied_suggestion_is_not_held_back_by_the_rate_limit(tracker):
    """Nothing is applied in advisory mode, so the next tick still suggests."""
    sys = make_system()
    sys.states.set(ROOM_A, 25.0)
    sys.runner.tick()
    first = sys.runner.zones[1]

    sys.clock.now += 60
    sys.states.set(ROOM_A, 25.0)
    sys.runner.tick()

    assert first.change is True
    assert sys.runner.zones[1].change is True
    assert sys.runner.zones[1].suggested >= first.suggested


def test_the_aircon_off_pauses_room_control_and_holds_the_set_point(tracker):
    sys = make_system(power=AcPower.OFF)
    sys.runner.set_enabled(True)

    setpoint = sensor_platform.RoomControlSuggestedSetpoint(sys.runner)
    status = sensor_platform.RoomControlStatus(sys.runner)
    assert status.native_value == "paused"
    assert status.extra_state_attributes["reason"] == "aircon_off"
    assert setpoint.native_value == 24
    assert setpoint.extra_state_attributes["change_suggested"] is False
    assert setpoint.extra_state_attributes["reason"] == "aircon_off"


def test_with_no_zone_mapped_the_status_gives_the_aircon_reason(tracker):
    sys = make_system(zones={}, power=AcPower.OFF)

    sys.runner.set_enabled(True)

    assert (sys.runner.status, sys.runner.reason.value) == ("paused", "aircon_off")


def test_with_no_zone_mapped_room_control_is_paused_with_no_rooms(tracker):
    sys = make_system(zones={})

    sys.runner.set_enabled(True)

    assert (sys.runner.status, sys.runner.reason.value) == ("paused", "no_rooms")


def test_room_control_reads_active_when_switched_on_and_nothing_is_paused(tracker):
    sys = make_active()

    sys.runner.tick()

    status = sensor_platform.RoomControlStatus(sys.runner)
    assert status.native_value == "active"
    assert status.extra_state_attributes["reason"] is None
    assert status.extra_state_attributes["zones"]["Room A"]["status"] == "active"


def test_suggestions_are_computed_with_the_switch_off(tracker):
    sys = make_system()
    sys.states.set(ROOM_A, 25.0)

    sys.runner.tick()

    damper = sensor_platform.RoomControlSuggestedDamper(sys.runner, sys.client.groups_by_id[1])
    assert sensor_platform.RoomControlStatus(sys.runner).native_value == "off"
    assert damper.native_value > 50
    assert damper.extra_state_attributes["change_suggested"] is True


def _stuck_room(sys):
    """Room A, damper fully open, stays 3 °C too warm for the wait."""
    sys.client.groups_by_id[1].status.damp = 100
    sys.states.set(ROOM_A, 25.0)
    sys.runner.set_enabled(True, start=False)
    run(sys, WAIT)


def test_the_suggested_set_point_follows_the_supervisor(tracker):
    sys = make_system()

    _stuck_room(sys)

    setpoint = sensor_platform.RoomControlSuggestedSetpoint(sys.runner)
    assert setpoint.native_value == 23
    assert setpoint.extra_state_attributes["change_suggested"] is True
    assert setpoint.extra_state_attributes["reason"] == "room_short"
    assert setpoint.extra_state_attributes["average_target"] == 22


def test_an_unapplied_set_point_suggestion_stays_across_ticks(tracker):
    """Nothing is applied in advisory mode, so the suggestion must not drop
    back to the current set-point while the room stays short."""
    sys = make_system()
    _stuck_room(sys)

    seen = []
    for _ in range(5):
        sys.clock.now += 60
        sys.states.set(ROOM_A, 25.0)
        sys.runner.tick()
        seen.append((sys.runner.setpoint.suggested, sys.runner.setpoint.change,
                     sys.runner.setpoint.reason.value))

    assert seen == [(23, True, "room_short")] * 5


def test_an_unapplied_easing_off_suggestion_stays_across_ticks(tracker):
    sys = make_system()  # the switch is off
    sys.client.groups_by_id[1].status.damp = _lowest(Config())

    seen = []
    for _ in range(5):
        sys.clock.now += 60
        sys.states.set(ROOM_A, 21.0)
        sys.runner.tick()
        seen.append((sys.runner.setpoint.suggested, sys.runner.setpoint.change, sys.runner.setpoint.reason.value))

    assert seen == [(25, True, "easing_off")] * 5
    assert sys.client.commands == []


def test_applying_a_suggested_set_point_starts_the_wait(tracker):
    """Once applied by hand, the next move waits from the change, as it would
    if room control had made it."""
    sys = make_system()
    _stuck_room(sys)
    sys.client.aircons_by_id[0].status.set_point = 23.0
    run(sys, WAIT)  # the change is seen 60 seconds in
    assert (sys.runner.setpoint.suggested, sys.runner.setpoint.change) == (23, False)

    run(sys, 60)

    assert (sys.runner.setpoint.suggested, sys.runner.setpoint.change) == (22, True)


# Availability of the advisory sensors


def test_the_suggested_damper_is_unavailable_until_the_first_tick(tracker):
    sys = make_system()
    damper = sensor_platform.RoomControlSuggestedDamper(sys.runner, sys.client.groups_by_id[1])
    assert damper.available is False

    sys.runner.tick()

    assert damper.available is True


def test_the_suggested_set_point_is_unavailable_until_the_first_tick(tracker):
    sys = make_system()
    setpoint = sensor_platform.RoomControlSuggestedSetpoint(sys.runner)
    assert setpoint.available is False

    sys.runner.tick()

    assert setpoint.available is True


def test_the_suggested_set_point_is_unavailable_without_a_set_point(tracker):
    sys = make_system()
    sys.client.aircons_by_id[0].status.set_point = None

    sys.runner.tick()

    assert sensor_platform.RoomControlSuggestedSetpoint(sys.runner).available is False


# PM note: the airflow floor can give a reason with no change


def test_a_floor_held_zone_shows_its_current_damper_and_no_change(tracker):
    sys = make_system()
    sys.client.groups_by_id[2].status.damp = 50  # the floor now bites
    sys.states.set(ROOM_A, 20.0)  # cool and 2 °C under: the logic would lower it
    sys.runner.set_enabled(True)

    assert sys.runner.zones[1].reason.value == "airflow_floor"
    damper = sensor_platform.RoomControlSuggestedDamper(sys.runner, sys.client.groups_by_id[1])
    assert damper.native_value == 50
    assert damper.extra_state_attributes["change_suggested"] is False
    zone = sensor_platform.RoomControlStatus(sys.runner).extra_state_attributes["zones"]["Room A"]
    assert zone["status"] == "advisory"
    assert zone["change_suggested"] is False
    assert zone["reason"] == "airflow_floor"


# #23 AC4, #24 AC2: with the switch off, no command reaches the client


def test_no_command_reaches_the_client_with_the_switch_off(tracker):
    sys = make_system()
    sys.runner.start()
    report_status(sys)
    for temperature in (25.0, 18.0, 26.0, 22.0):
        sys.clock.now += 400
        sys.states.set(ROOM_A, temperature)
        tracker.fire_state(ROOM_A)
        tracker.fire_timer()
    sys.client.aircons_by_id[0].status.set_point = 21.0
    tracker.fire_timer()
    sys.runner.stop()

    assert sys.client.commands == []


def test_the_switch_sends_no_command(tracker):
    sys = make_system()
    switch = switch_platform.RoomControlSwitch(sys.runner)

    asyncio.run(switch.async_turn_on())
    asyncio.run(switch.async_turn_off())

    assert sys.client.commands == []


# AC1: the switch


def _restored(switch, last_state):
    async def last():
        return last_state

    switch.async_get_last_state = last
    added(switch)


def test_the_switch_is_off_on_a_fresh_install(tracker):
    sys = make_system()
    switch = switch_platform.RoomControlSwitch(sys.runner)

    _restored(switch, None)

    assert switch.is_on is False
    assert sys.runner.enabled is False


def test_the_switch_comes_back_on_after_a_restart(tracker):
    sys = make_system()
    switch = switch_platform.RoomControlSwitch(sys.runner)

    _restored(switch, SimpleNamespace(state="on"))

    assert switch.is_on is True
    # No status has arrived since start-up yet (#24).
    assert (sys.runner.status, sys.runner.reason.value) == ("paused", "waiting_for_status")


def test_the_switch_comes_back_off_after_a_restart(tracker):
    sys = make_system()
    switch = switch_platform.RoomControlSwitch(sys.runner)

    _restored(switch, SimpleNamespace(state="off"))

    assert switch.is_on is False


def test_turning_the_switch_on_and_off_changes_the_status(tracker):
    sys = make_system()
    sys.runner.start()
    report_status(sys)
    switch = switch_platform.RoomControlSwitch(sys.runner)

    asyncio.run(switch.async_turn_on())
    assert (switch.is_on, sys.runner.status) == (True, "active")
    asyncio.run(switch.async_turn_off())
    assert (switch.is_on, sys.runner.status) == (False, "off")


def test_the_switch_identity(tracker):
    switch = switch_platform.RoomControlSwitch(make_system().runner)

    assert switch.unique_id == "at2plus_ac_0_room_control"
    assert switch.name == "Room control"
    assert switch.device_info == AIRCON_DEVICE


# AC6: new entities and their unique IDs


def test_the_advisory_sensor_identities(tracker):
    sys = make_system()
    damper = sensor_platform.RoomControlSuggestedDamper(sys.runner, sys.client.groups_by_id[1])
    setpoint = sensor_platform.RoomControlSuggestedSetpoint(sys.runner)
    status = sensor_platform.RoomControlStatus(sys.runner)

    assert (damper.unique_id, damper.name, damper.native_unit_of_measurement) == (
        "at2plus_group_1_room_control_damper", "Room A suggested damper", "%")
    assert (setpoint.unique_id, setpoint.name, setpoint.native_unit_of_measurement) == (
        "at2plus_ac_0_room_control_setpoint", "Suggested set-point", "°C")
    assert (status.unique_id, status.name) == ("at2plus_ac_0_room_control_status", "Room control status")
    assert damper.device_info == setpoint.device_info == status.device_info == AIRCON_DEVICE


def test_sensor_setup_adds_a_suggested_damper_and_off_target_for_controlled_zones_only(tracker):
    sys = make_system()
    hass = SimpleNamespace(data={"airtouch2plus": {"entry": sys.client}}, states=sys.states)
    entry = SimpleNamespace(entry_id="entry", async_on_unload=lambda func: None, runtime_data=sys.runner)
    sys.client.console_temperatures = {}
    sys.client.add_console_temperature_callback = lambda cb: (lambda: None)
    entities = []

    asyncio.run(sensor_platform.async_setup_entry(hass, entry, entities.extend))

    room_control = sorted(e.unique_id for e in entities if "room_control" in e.unique_id)
    assert room_control == [
        "at2plus_ac_0_room_control_setpoint",
        "at2plus_ac_0_room_control_status",
        "at2plus_group_1_room_control_damper",
        "at2plus_group_1_room_control_off_target",
    ]


def test_switch_setup_adds_the_room_control_switch(tracker):
    sys = make_system()
    hass = SimpleNamespace(data={"airtouch2plus": {"entry": sys.client}})
    entry = SimpleNamespace(entry_id="entry", runtime_data=sys.runner)
    entities = []

    asyncio.run(switch_platform.async_setup_entry(hass, entry, entities.extend))

    assert [e.unique_id for e in entities] == ["at2plus_ac_0_room_control"]


def test_the_switch_platform_is_loaded():
    assert "switch" in integration.PLATFORMS


# Setup and AC5: unload


class SetupClient(FakeClient):
    def __init__(self, host):
        super().__init__()
        FakeAircon(self)
        FakeGroup(self, 1, "Room A")

    async def connect(self):
        return True

    def run(self):
        pass

    async def wait_for_ac(self):
        pass

    async def stop(self):
        self.stopped = True


def test_setup_starts_room_control_from_the_entry_options(tracker, monkeypatch):
    async def forward(entry, platforms):
        pass

    monkeypatch.setattr(integration, "At2PlusClient", SetupClient)
    monkeypatch.setattr(integration, "migrate_zone_devices", lambda *args: None)
    hass = SimpleNamespace(data={}, config_entries=SimpleNamespace(async_forward_entry_setups=forward))
    entry = SimpleNamespace(
        entry_id="e1", data={"host": "192.0.2.1"},
        options={"zones": {"1": {"sensor": ROOM_A, "target": 21.5}}},
        add_update_listener=lambda listener: None, async_on_unload=lambda func: None,
    )

    assert asyncio.run(integration.async_setup_entry(hass, entry)) is True

    assert isinstance(entry.runtime_data, RoomControlRunner)
    assert [ids for ids, _ in tracker.state_listeners] == [[ROOM_A]]
    assert len(tracker.timers) == 1


def test_a_failed_setup_leaves_no_room_control_timer_or_listener(tracker, monkeypatch):
    async def forward(entry, platforms):
        pass

    def fail(listener):
        raise RuntimeError("setup failed late")

    monkeypatch.setattr(integration, "At2PlusClient", SetupClient)
    monkeypatch.setattr(integration, "migrate_zone_devices", lambda *args: None)
    hass = SimpleNamespace(data={}, config_entries=SimpleNamespace(async_forward_entry_setups=forward))
    entry = SimpleNamespace(
        entry_id="e1", data={"host": "192.0.2.1"},
        options={"zones": {"1": {"sensor": ROOM_A, "target": 21.5}}},
        add_update_listener=fail, async_on_unload=lambda func: None,
    )

    with pytest.raises(RuntimeError):
        asyncio.run(integration.async_setup_entry(hass, entry))

    live = len(tracker.timers) + len(tracker.state_listeners) - len(tracker.unsubscribed)
    assert live == 0


def test_unloading_the_entry_stops_the_timer_and_the_listeners(tracker):
    sys = make_system()
    sys.runner.start()

    async def unload_platforms(entry, platforms):
        return True

    async def stop():
        pass

    sys.client.stop = stop
    hass = SimpleNamespace(
        data={"airtouch2plus": {"e1": sys.client}},
        config_entries=SimpleNamespace(async_unload_platforms=unload_platforms),
    )
    entry = SimpleNamespace(entry_id="e1", runtime_data=sys.runner)

    assert asyncio.run(integration.async_unload_entry(hass, entry)) is True

    assert sorted(tracker.unsubscribed) == ["state", "timer"]


# Issue #24 AC1: switched on, a recommended change is sent once, as a multiple of 5


def test_switched_on_a_recommended_damper_change_is_sent_once(tracker):
    sys = make_active()

    warm_tick(sys)

    assert sys.client.commands == [("set_damp", (85,))]
    assert sys.hass.tasks == 1


@pytest.mark.parametrize("step", [3, 7])
def test_a_sent_damper_is_always_a_multiple_of_5(tracker, step):
    sys = make_active(config=tuned(step=step))

    warm_tick(sys)  # the logic asks for 84

    assert damper_sends(sys, 1) == [85]


def test_a_change_that_rounds_to_the_current_damper_is_not_sent(tracker):
    sys = make_active(config=tuned(step=3, kp_cool=5.0))

    warm_tick(sys, temperature=22.4)  # the logic asks for 51; 50 as a multiple of 5
    advice = sys.runner.zones[1]
    assert (advice.suggested, advice.change, sys.client.commands) == (50, False, [])
    warm_tick(sys)  # not sent, so not rate limited

    assert damper_sends(sys, 1) == [70]


@pytest.mark.parametrize("temperature, suggested, change", [(22.4, 50, False), (25.0, 65, True)])
def test_switched_off_the_suggestion_is_the_damper_that_would_be_sent(
        tracker, temperature, suggested, change):
    """Advisory mode shows the same rounded damper the switch would send."""
    sys = make_system(config=tuned(step=3, kp_cool=5.0))
    sys.runner.start()
    report_status(sys)

    warm_tick(sys, temperature=temperature)  # the logic asks for 51, or 66

    advice = sys.runner.zones[1]
    assert (advice.suggested, advice.change) == (suggested, change)
    assert sys.client.commands == []


@pytest.mark.parametrize("enabled", [False, True])
def test_a_saved_step_of_3_reads_within_step_when_the_damper_rounds_to_the_current_one(
        tracker, enabled):
    """#72: a step saved before it had to be a multiple of 5 reads as 5, so the
    logic rounds as the runner does and the reason agrees with no change."""
    sys = make_system(config=config_from_options({"step": 3, "kp_cool": 5.0, "ki_cool": 0.02}).config)
    sys.runner.start()
    sys.runner.set_enabled(enabled, start=False)
    report_status(sys)

    warm_tick(sys, temperature=22.4)  # 50 + 5 x 0.4 = 52: 50 as a multiple of 5

    status = sensor_platform.RoomControlStatus(sys.runner)
    zone = status.extra_state_attributes["zones"]["Room A"]
    assert (zone["reason"], zone["change_suggested"], zone["suggested_damper"]) == (
        "within_step", False, 50)
    assert sys.client.commands == []


def test_a_zone_minimum_of_0_never_sends_a_damper_below_5(tracker):
    """A 0% damper may close the zone on the controller: room control never
    turns a zone off, so the lowest damper it sends is 5%."""
    sys = make_active(config=tuned(zone_min=0))

    warm_tick(sys, temperature=15.0)  # far too cold in cool mode: the logic asks for 0

    assert damper_sends(sys, 1) == [5]
    assert (sys.runner.zones[1].suggested, sys.runner.zones[1].change) == (5, True)


def test_a_zone_minimum_of_0_suggests_5_with_the_switch_off(tracker):
    sys = make_system(config=tuned(zone_min=0))
    sys.runner.start()
    report_status(sys)

    warm_tick(sys, temperature=15.0)

    assert (sys.runner.zones[1].suggested, sys.runner.zones[1].change) == (5, True)
    assert sys.client.commands == []


def floor_system():
    """Room A at its target; Room B (uncontrolled) at 20%, so the airflow
    floor raises Room A's damper, without waiting for the rate limit."""
    sys = make_active()
    set_damper(sys, 2, 20)
    return sys


def test_the_airflow_floor_does_not_resend_a_damper_still_in_flight(tracker):
    sys = floor_system()

    warm_tick(sys, temperature=22.0)  # the floor sends 80
    for _ in range(3):  # sensor reports before the controller's echo
        warm_tick(sys, seconds=10, temperature=22.0)

    assert damper_sends(sys, 1) == [80]


def test_the_airflow_floor_resends_after_a_failed_send(tracker):
    """Locks in existing behaviour: a failed send drops its record, so the
    in-flight check above doesn't block the retry."""
    sys = floor_system()
    sys.client.fail_sends = True

    warm_tick(sys, temperature=22.0)  # 80 fails
    warm_tick(sys, seconds=10, temperature=22.0)

    assert damper_sends(sys, 1) == [80, 80]


def test_a_sent_damper_is_not_sent_again_until_the_rate_limit_passes(tracker):
    """No echo yet: the zone still reads 50, but the change was sent."""
    sys = make_active()

    warm_tick(sys)  # sent at 60 s
    warm_tick(sys)
    warm_tick(sys, seconds=180)  # 240 s after the send
    assert damper_sends(sys, 1) == [85]
    warm_tick(sys)  # 300 s after the send

    assert len(damper_sends(sys, 1)) == 2


# Issue #24 AC2: switch off, nothing sent


def test_turning_the_switch_off_stops_all_changes(tracker):
    sys = make_active()
    warm_tick(sys)

    sys.runner.set_enabled(False)
    for _ in range(5):
        warm_tick(sys, seconds=400, temperature=26.0)

    assert sys.client.commands == [("set_damp", (85,))]


# Issue #24 AC3: paused or starting up, nothing sent and the status says why


def test_nothing_is_sent_while_disconnected_and_sends_resume_after(tracker):
    sys = make_active()

    sys.client.set_connected(False)
    warm_tick(sys)
    assert sys.client.commands == []
    assert (sys.runner.status, sys.runner.reason.value) == ("paused", "disconnected")

    sys.client.set_connected(True)
    report_status(sys)
    warm_tick(sys)
    assert len(damper_sends(sys, 1)) == 1


def test_nothing_is_sent_in_an_unserved_mode(tracker):
    sys = make_active(mode=AcMode.DRY)

    warm_tick(sys)
    assert sys.client.commands == []
    assert (sys.runner.status, sys.runner.reason.value) == ("paused", "mode_not_served")

    sys.client.aircons_by_id[0].status.mode = AcMode.COOL
    warm_tick(sys)
    assert len(damper_sends(sys, 1)) == 1


def test_a_restored_switch_sends_nothing_before_a_status_arrives(tracker):
    sys = make_system()
    sys.runner.start()
    sys.states.set(ROOM_A, 25.0)
    switch = switch_platform.RoomControlSwitch(sys.runner)

    _restored(switch, SimpleNamespace(state="on"))
    warm_tick(sys)
    assert sys.client.commands == []
    assert (sys.runner.status, sys.runner.reason.value) == ("paused", "waiting_for_status")

    report_status(sys)
    warm_tick(sys)
    assert len(damper_sends(sys, 1)) == 1


def test_a_reconnect_waits_for_a_fresh_aircon_and_zone_status(tracker):
    sys = make_active()

    sys.client.set_connected(False)
    sys.client.set_connected(True)
    warm_tick(sys)
    assert sys.client.commands == []
    assert (sys.runner.status, sys.runner.reason.value) == ("paused", "waiting_for_status")

    report_status(sys, groups=False)
    warm_tick(sys)
    assert sys.client.commands == []

    report_status(sys, aircon=False)
    warm_tick(sys)
    assert len(damper_sends(sys, 1)) == 1


def test_start_up_waits_for_a_numeric_room_temperature_then_trusts_it(tracker):
    """Change-only sensors can stay silent after a restart: a numeric state
    the stale check accepts is enough, without waiting for a new report."""
    sys = make_active()

    warm_tick(sys, temperature="unavailable")
    assert sys.client.commands == []
    assert (sys.runner.status, sys.runner.reason.value) == ("paused", "sensor_stale")

    sys.clock.now += 60
    sys.states.set(ROOM_A, 25.0, age=2 * 3600)
    sys.runner.tick()
    assert len(damper_sends(sys, 1)) == 1


# Issue #24 AC4: manual change wins


def test_the_runners_own_change_does_not_hold_the_zone(tracker):
    sys = make_active()
    warm_tick(sys)

    echo(sys)
    warm_tick(sys)

    assert sys.runner.zones[1].reason.value != "manual_hold"
    assert sys.runner.status == "active"


def test_a_damper_changed_by_hand_holds_the_zone_then_control_resumes(tracker):
    sys = make_active(manual_hold=600.0)
    warm_tick(sys)  # 60 s: sends 85
    echo(sys)
    warm_tick(sys)

    set_damper(sys, 1, 60)  # changed on the console
    warm_tick(sys)  # 180 s: held until 780 s
    status = sensor_platform.RoomControlStatus(sys.runner)
    assert (status.native_value, status.extra_state_attributes["reason"]) == ("paused", "manual_hold")
    zone = status.extra_state_attributes["zones"]["Room A"]
    assert (zone["status"], zone["reason"], zone["current_damper"]) == ("paused", "manual_hold", 60)

    for _ in range(8):  # to 660 s
        warm_tick(sys)
    assert damper_sends(sys, 1) == [85]

    warm_tick(sys, seconds=120)  # 780 s: the hold is over
    # Control starts afresh from the damper set by hand: 60 plus the proportional step.
    assert damper_sends(sys, 1) == [85, 90]


def test_a_damper_changed_while_the_switch_is_off_does_not_hold_the_zone(tracker):
    sys = make_system()
    sys.runner.start()
    report_status(sys)
    sys.runner.tick()

    set_damper(sys, 1, 70)
    sys.runner.tick()
    sys.runner.set_enabled(True)
    warm_tick(sys)

    assert len(damper_sends(sys, 1)) == 1


def test_turning_the_switch_off_ends_a_manual_hold(tracker):
    sys = make_active()
    set_damper(sys, 1, 70)
    warm_tick(sys)
    assert sys.runner.zones[1].reason.value == "manual_hold"

    sys.runner.set_enabled(False)

    assert sys.runner.zones[1].reason.value != "manual_hold"


def test_a_held_zone_still_counts_towards_the_airflow_floor(tracker):
    sys = make_active(zones={1: ZoneSettings(sensor=ROOM_A, target=22.0),
                             2: ZoneSettings(sensor=ROOM_B, target=22.0)})
    set_damper(sys, 2, 80)  # Room B changed by hand
    sys.states.set(ROOM_B, 22.0)

    warm_tick(sys, temperature=20.0)  # Room A 2 °C under target: it wants less air

    assert sys.runner.zones[2].reason.value == "manual_hold"
    assert damper_sends(sys, 1) == [30]
    assert damper_sends(sys, 2) == []


# Issue #24 AC5: a failed send


def test_a_failed_send_is_logged_once_and_retried_on_a_later_tick(tracker, caplog):
    sys = make_active()
    sys.client.fail_sends = True

    with caplog.at_level(logging.WARNING):
        warm_tick(sys)  # 60 s: fails, and doesn't raise
        for _ in range(4):  # to 300 s
            warm_tick(sys)
        assert len(damper_sends(sys, 1)) == 1
        warm_tick(sys)  # 360 s: a later tick tries again

    assert len(damper_sends(sys, 1)) == 2
    warnings = [r for r in caplog.records
                if r.name == runner_module.__name__ and r.levelno >= logging.WARNING]
    assert len(warnings) == 1


def test_a_console_change_to_the_value_of_a_failed_send_holds_the_zone(tracker):
    """A failed send usually doesn't reach the controller. If it did, its echo
    starts a hold: the fail-safe outcome."""
    sys = make_active()
    sys.client.fail_sends = True
    warm_tick(sys)  # 60 s: 85 fails

    set_damper(sys, 1, 85)  # changed on the console, to the same value
    warm_tick(sys)

    assert sys.runner.zones[1].reason.value == "manual_hold"


def hold_sends(sys):
    """Sends wait until the test runs them, as on a slow connection."""
    pending = []
    sys.hass.async_create_task = lambda coro, name=None, eager_start=True: pending.append(coro)
    return pending


def run_send(sys, coro, fail):
    sys.client.fail_sends = fail
    asyncio.run(coro)


def test_an_older_failed_send_leaves_a_newer_sends_echo_unheld(tracker):
    """Two sends to one zone in flight: the older one fails after the newer
    one was sent. The newer send's echo is still the runner's own change."""
    sys = make_active()  # Room A at its target: the runner wants no change
    pending = hold_sends(sys)
    zone = SimpleNamespace(zone_id=1, damper=50)
    sys.runner._send_damper(zone, 85)
    sys.runner._send_damper(zone, 90)

    run_send(sys, pending[0], fail=True)  # 85 fails
    run_send(sys, pending[1], fail=False)  # 90 goes through
    set_damper(sys, 1, 90)  # its echo
    sys.clock.now += 60
    tracker.fire_timer()

    assert sys.runner.zones[1].reason.value != "manual_hold"


def test_two_sends_to_one_zone_failing_in_turn_raise_nothing(tracker):
    sys = make_active()
    pending = hold_sends(sys)
    zone = SimpleNamespace(zone_id=1, damper=50)
    sys.runner._send_damper(zone, 85)
    sys.runner._send_damper(zone, 90)

    run_send(sys, pending[0], fail=True)  # 85 fails
    run_send(sys, pending[1], fail=True)  # 90 fails: no record of it left to drop

    set_damper(sys, 1, 90)  # changed on the console, to the value of the failed send
    sys.clock.now += 60
    tracker.fire_timer()
    assert sys.runner.zones[1].reason.value == "manual_hold"


# Issue #71 item 2: a fresh status that doesn't show a send drops its record


@pytest.mark.parametrize("zone_off", [False, True], ids=["unchanged", "zone_turned_off"])
def test_a_fresh_status_without_the_sent_damper_lets_a_later_console_change_hold(
        tracker, zone_off):
    """The send went through but didn't take: the next zone status shows
    another damper (or the zone turned off at the same moment). A later
    console change to the value sent is the user's, not the runner's echo."""
    sys = make_active()
    warm_tick(sys)  # 60 s: sends 85
    report_status(sys)  # a fresh zone status, still at 50
    if zone_off:
        sys.client.groups_by_id[1].status.power = GroupPower.OFF
    warm_tick(sys)

    set_damper(sys, 1, 85)  # changed on the console, to the value sent
    sys.client.groups_by_id[1].status.power = GroupPower.ON
    warm_tick(sys)

    assert damper_sends(sys, 1) == [85]
    assert sys.runner.zones[1].reason.value == "manual_hold"


def test_a_status_already_in_hand_when_the_send_went_out_keeps_its_record(tracker):
    """A zone status that arrives after the tick but before the send goes out
    (a slow connection) can't show the send: its echo is still the runner's."""
    sys = make_active()
    pending = hold_sends(sys)
    warm_tick(sys)  # 60 s: 85 waits to go out
    report_status(sys)  # a zone status, still at 50, before it does
    run_send(sys, pending[0], fail=False)
    warm_tick(sys)  # no status since the send

    set_damper(sys, 1, 85)  # the echo
    warm_tick(sys)

    assert sys.runner.zones[1].reason.value != "manual_hold"


@pytest.mark.parametrize("older_out_first", [True, False], ids=["older_out_first", "newer_queued_first"])
def test_a_status_before_a_newer_send_goes_out_keeps_the_newer_record(tracker, older_out_first):
    """Two sends to one zone: a status after the older one went out, but
    before the newer one does, can't show the newer one."""
    sys = make_active()  # Room A at its target: the runner wants no change
    pending = hold_sends(sys)
    zone = SimpleNamespace(zone_id=1, damper=50)
    sys.runner._send_damper(zone, 85)
    if older_out_first:
        run_send(sys, pending[0], fail=False)
    sys.runner._send_damper(zone, 90)
    if not older_out_first:
        run_send(sys, pending[0], fail=False)
    report_status(sys)  # still at 50
    sys.clock.now += 60
    tracker.fire_timer()

    run_send(sys, pending[1], fail=False)
    set_damper(sys, 1, 90)  # the newer send's echo
    sys.clock.now += 60
    tracker.fire_timer()

    assert sys.runner.zones[1].reason.value != "manual_hold"


# Issue #24 AC6: no zone is turned on or off


def test_the_runner_only_sets_dampers_and_leaves_an_off_zone_alone(tracker):
    sys = make_active()
    for temperature in (25.0, 18.0, 26.0, 19.0):
        warm_tick(sys, seconds=400, temperature=temperature)
        echo(sys)
    sent = len(sys.client.commands)

    sys.client.groups_by_id[1].status.power = GroupPower.OFF
    for temperature in (25.0, 18.0):
        warm_tick(sys, seconds=400, temperature=temperature)

    assert sent > 0
    assert len(sys.client.commands) == sent
    assert {name for name, _ in sys.client.commands} == {"set_damp"}


# Issue #25, #110: the set-point. Rules that differ by mode are run in both:
# heating mirrors every temperature about 22 °C, Room A's target.


WAIT = 75 * 60.0
COOLING, HEATING = AcMode.COOL, AcMode.HEAT
MODES = pytest.mark.parametrize("mode", [COOLING, HEATING], ids=["cooling", "heating"])


def flip(mode, temperature):
    """A cooling temperature or set-point, or its mirror when heating."""
    return temperature if mode is COOLING else 44 - temperature


def setpoints_sent(sys):
    return [args[0] for name, args in sys.client.aircons_by_id[0].calls if name == "set_setpoint"]


def report_aircon(sys, **values):
    """An aircon status with new values: the runner's echo, or a change on
    the console or the app."""
    ac = sys.client.aircons_by_id[0]
    ac.status = SimpleNamespace(**{**vars(ac.status), **values})


def set_setpoint(sys, value):
    report_aircon(sys, set_point=float(value))


def make_stuck(damper=100, temperature=25.0, mode=COOLING, **kwargs):
    """Already running, switched on, with a fresh status. Room A, at `damper`,
    is 3 °C under-served from now on, so a push is due after the wait."""
    sys = make_system(**{"set_point": float(flip(mode, 24)), "mode": mode, **kwargs})
    sys.client.groups_by_id[1].status.damp = damper
    sys.states.set(ROOM_A, flip(mode, temperature))
    sys.runner.start()
    sys.runner.set_enabled(True, start=False)
    report_status(sys)
    return sys


def run(sys, seconds, every=60, temperature=25.0):
    for _ in range(int(seconds // every)):
        sys.clock.now += every
        sys.states.set(ROOM_A, temperature)
        sys.runner.tick()


def setpoint_warnings(caplog):
    return [r for r in caplog.records
            if r.name == runner_module.__name__ and r.levelno >= logging.WARNING]


# Starts (#110)


def make_off(mode=COOLING, set_point=26, **kwargs):
    """The switch on and the aircon off, with a fresh status. Room A's target
    is 22, its damper at 50."""
    sys = make_system(**{"mode": mode, "set_point": float(flip(mode, set_point)), "power": AcPower.OFF, **kwargs})
    sys.runner.start()
    sys.runner.set_enabled(True)
    report_status(sys)
    run(sys, 60, temperature=22.0)
    assert sys.client.commands == []
    return sys


def assert_started(sys, setpoint=22):
    assert damper_sends(sys, 1) == [100]
    assert setpoints_sent(sys) == [setpoint]
    assert sys.runner.setpoint.reason.value == "started"
    assert sys.runner.zones[1].reason.value == "started"
    assert damper_sends(sys, 2) == []  # no sensor: left alone
    assert {name for name, _ in sys.client.commands} == {"set_damp", "set_setpoint"}


@MODES
def test_the_aircon_turning_on_is_a_start(tracker, mode):
    sys = make_off(mode)

    report_aircon(sys, power=AcPower.ON)
    run(sys, 60, temperature=22.0)

    assert_started(sys)


@MODES
def test_the_switch_turning_on_while_the_aircon_runs_is_a_start(tracker, mode):
    sys = make_system(mode=mode, set_point=float(flip(mode, 26)))
    sys.runner.start()
    report_status(sys)
    run(sys, 60, temperature=22.0)

    sys.runner.set_enabled(True)

    assert_started(sys)


@pytest.mark.parametrize("before, after, average", [
    (AcMode.COOL, AcMode.HEAT, 22), (AcMode.HEAT, AcMode.COOL, 23),
    (AcMode.AUTO_COOL, AcMode.AUTO_HEAT, 22), (AcMode.AUTO_HEAT, AcMode.AUTO_COOL, 23),
])
@pytest.mark.parametrize("between", [None, AcMode.AUTO, AcMode.FAN])
def test_changing_between_cooling_and_heating_is_a_start(tracker, before, after, average, between):
    sys = make_active(mode=before, zones={1: ZoneSettings(sensor=ROOM_A, target=22.5)}, set_point=25.0)
    run(sys, 60, temperature=22.5)
    if between is not None:
        report_aircon(sys, mode=between)
        run(sys, 60, temperature=22.5)
    assert sys.client.commands == []

    report_aircon(sys, mode=after)
    run(sys, 60, temperature=22.5)

    assert_started(sys, average)


@pytest.mark.parametrize("passing", [AcMode.AUTO, AcMode.DRY, AcMode.AUTO_COOL])
def test_passing_through_another_mode_and_back_is_not_a_start(tracker, passing):
    sys = make_active()
    for mode in (passing, AcMode.COOL):
        report_aircon(sys, mode=mode)
        run(sys, 60, temperature=22.0)

    assert sys.client.commands == []


def test_a_start_at_the_average_already_only_opens_the_dampers(tracker):
    sys = make_off(set_point=22)

    report_aircon(sys, power=AcPower.ON)
    run(sys, 60, temperature=22.0)

    assert sys.client.commands == [("set_damp", (100,))]


def test_a_home_assistant_restart_while_the_aircon_runs_is_not_a_start(tracker):
    sys = make_system()
    sys.runner.start()
    _restored(switch_platform.RoomControlSwitch(sys.runner), SimpleNamespace(state="on"))
    report_status(sys)
    run(sys, 300, temperature=22.0)

    assert sys.runner.status == "active"
    assert sys.client.commands == []


def test_a_reconnect_while_the_aircon_runs_is_not_a_start(tracker):
    sys = make_active()
    run(sys, 60, temperature=22.0)
    sys.client.set_connected(False)
    run(sys, 600, temperature=22.0)
    sys.client.set_connected(True)
    report_status(sys)
    run(sys, 300, temperature=22.0)

    assert sys.client.commands == []


def test_with_the_switch_off_the_aircon_turning_on_starts_nothing(tracker):
    sys = make_system(power=AcPower.OFF)
    sys.runner.start()
    report_status(sys)
    run(sys, 60, temperature=22.0)
    report_aircon(sys, power=AcPower.ON)
    run(sys, 60, temperature=22.0)

    assert sys.client.commands == []


def test_a_start_waits_for_a_fresh_status(tracker):
    sys = make_system(set_point=26.0)
    sys.runner.start()
    sys.runner.set_enabled(True)
    run(sys, 120, temperature=22.0)
    assert sys.client.commands == []

    report_status(sys)
    run(sys, 60, temperature=22.0)

    assert_started(sys)


def test_a_start_waits_for_a_usable_room(tracker):
    sys = make_off()
    report_aircon(sys, power=AcPower.ON)
    run(sys, 300, temperature="unavailable")
    assert sys.client.commands == []

    run(sys, 60, temperature=22.0)

    assert_started(sys)


def test_switching_off_calls_off_a_start_still_waiting(tracker):
    sys = make_off()
    report_aircon(sys, power=AcPower.ON)
    run(sys, 60, temperature="unavailable")
    sys.runner.set_enabled(False)
    _restored(switch_platform.RoomControlSwitch(sys.runner), SimpleNamespace(state="on"))
    run(sys, 60, temperature=22.0)

    assert sys.client.commands == []


def test_a_start_ends_a_manual_hold(tracker):
    sys = make_active(set_point=22.0)
    run(sys, 60, temperature=22.0)
    set_damper(sys, 1, 70)
    run(sys, 60, temperature=22.0)
    assert sys.runner.zones[1].reason.value == "manual_hold"

    report_aircon(sys, power=AcPower.OFF)
    run(sys, 60, temperature=22.0)
    report_aircon(sys, power=AcPower.ON)
    run(sys, 60, temperature=22.0)

    assert damper_sends(sys, 1) == [100]
    assert sys.runner.zones[1].reason.value == "started"
    run(sys, 60, temperature=22.0)
    assert sys.runner.zones[1].reason.value != "manual_hold"


def test_a_start_leaves_a_zone_that_is_off_alone_and_out_of_the_average(tracker):
    sys = make_off(zones={1: ZoneSettings(sensor=ROOM_A, target=22.0), 2: ZoneSettings(sensor=ROOM_B, target=26.0)})
    sys.states.set(ROOM_B, 26.0)
    sys.client.groups_by_id[2].status.power = GroupPower.OFF

    report_aircon(sys, power=AcPower.ON)
    run(sys, 60, temperature=22.0)

    assert_started(sys)


# When a start counts as a move (#110)


def over_served(sys, mode, seconds):
    """Room A 4 °C over-served; the controller echoes what was sent. Its
    damper is at the lowest setting 10 minutes after a start."""
    for _ in range(int(seconds // 60)):
        echo(sys)
        if setpoints_sent(sys):
            set_setpoint(sys, setpoints_sent(sys)[-1])
        run(sys, 60, temperature=flip(mode, 18.0))


@MODES
def test_after_the_aircon_turns_on_easing_off_goes_at_once(tracker, mode):
    sys = make_off(mode)
    report_aircon(sys, power=AcPower.ON)
    over_served(sys, mode, 900)
    assert setpoints_sent(sys) == [22, flip(mode, 23)]
    assert sys.clock.now - START < WAIT

    over_served(sys, mode, WAIT - 900)
    assert setpoints_sent(sys) == [22, flip(mode, 23)]
    over_served(sys, mode, 900)
    assert setpoints_sent(sys) == [22, flip(mode, 23), flip(mode, 24)]


def switched_on_at(mode, set_point):
    sys = make_system(mode=mode, set_point=float(flip(mode, set_point)))
    sys.runner.start()
    report_status(sys)
    sys.runner.set_enabled(True)
    return sys


@MODES
def test_a_start_that_changes_the_set_point_of_a_running_aircon_is_a_move(tracker, mode):
    sys = switched_on_at(mode, 20)
    assert sys.runner.last_move == START

    over_served(sys, mode, WAIT - 60)
    assert setpoints_sent(sys) == [22]
    over_served(sys, mode, 60)
    assert setpoints_sent(sys) == [22, flip(mode, 23)]


@MODES
def test_a_start_that_leaves_the_set_point_is_not_a_move(tracker, mode):
    sys = switched_on_at(mode, 22)
    assert sys.runner.last_move is None

    over_served(sys, mode, 900)

    assert setpoints_sent(sys) == [flip(mode, 23)]


@MODES
def test_a_start_on_a_running_aircon_watches_the_rooms_afresh(tracker, mode):
    """Room A has been 3 °C under-served for 80 minutes at the lowest damper
    before the switch turns on, at the average already. The start opens the
    damper, and that gets its 75 minutes to help."""
    sys = make_system(mode=mode, set_point=22.0)
    set_damper(sys, 1, _lowest(Config()))
    sys.runner.start()
    report_status(sys)
    run(sys, 80 * 60, temperature=flip(mode, 25.0))

    sys.runner.set_enabled(True)
    echo(sys)
    run(sys, WAIT - 60, temperature=flip(mode, 25.0))
    assert (damper_sends(sys, 1), setpoints_sent(sys)) == ([100], [])

    run(sys, 60, temperature=flip(mode, 25.0))
    assert setpoints_sent(sys) == [flip(mode, 21)]


@MODES
@pytest.mark.parametrize("waits_for", ["a room", "a zone status"])
def test_a_start_that_had_to_wait_after_the_aircon_turned_on_is_not_a_move(tracker, mode, waits_for):
    sys = make_off(mode)
    if waits_for == "a zone status":
        sys.client.set_connected(False)
        sys.client.set_connected(True)
    report_aircon(sys, power=AcPower.ON)
    run(sys, 300, temperature="unavailable" if waits_for == "a room" else flip(mode, 18.0))
    assert sys.client.commands == []

    report_status(sys)
    over_served(sys, mode, 900)

    assert setpoints_sent(sys) == [22, flip(mode, 23)]


def test_an_aircon_that_turned_on_with_the_switch_off_was_already_running(tracker):
    sys = make_system(power=AcPower.OFF, set_point=20.0)
    sys.runner.start()
    report_status(sys)
    run(sys, 60, temperature=22.0)
    report_aircon(sys, power=AcPower.ON)
    run(sys, 600, temperature=22.0)

    sys.runner.set_enabled(True)

    assert setpoints_sent(sys) == [22]
    assert sys.runner.last_move == sys.clock.now


def test_changing_sides_after_the_aircon_turned_on_is_a_start_on_a_running_aircon(tracker):
    sys = make_off(set_point=22, zones={1: ZoneSettings(sensor=ROOM_A, target=22.5)})
    report_aircon(sys, power=AcPower.ON)
    run(sys, 60, temperature=22.5)
    assert sys.runner.last_move is None

    set_setpoint(sys, 23)  # the start's echo
    report_aircon(sys, mode=AcMode.HEAT)
    run(sys, 60, temperature=22.5)

    assert setpoints_sent(sys) == [23, 22]
    assert sys.runner.last_move == sys.clock.now


def test_a_start_that_leaves_the_set_point_keeps_the_wait_of_the_move_before(tracker):
    """Switched off and on again 10 minutes after a change by hand to the
    average: the rooms still feel the set-point before it."""
    sys = make_active(set_point=24.0)
    run(sys, 60, temperature=22.0)
    set_setpoint(sys, 22)
    run(sys, 60, temperature=22.0)
    changed = sys.clock.now
    run(sys, 600, temperature=22.0)
    sys.runner.set_enabled(False)
    sys.runner.set_enabled(True)

    assert sys.runner.last_move == changed


def test_before_the_starts_echo_nothing_moves_the_set_point_on(tracker):
    """The aircon still reports 26 and the old dampers, at the lowest: the
    start's own set-point and dampers count, so this isn't easing off yet."""
    sys = make_off(set_point=26)
    set_damper(sys, 1, _lowest(Config()))
    run(sys, 60, temperature=20.0)
    report_aircon(sys, power=AcPower.ON)
    run(sys, 120, temperature=20.0)

    assert set(setpoints_sent(sys)) == {22}


def test_easing_off_before_the_starts_echo_steps_from_the_set_point_sent(tracker):
    """The zones echo the start but the aircon still reports 26: easing off
    is a step from the average, 22, not from 26."""
    sys = make_off(set_point=26, config=tuned(min_interval=60.0, kp_cool=50.0))
    report_aircon(sys, power=AcPower.ON)
    for _ in range(3):  # opens, then closes to the lowest setting in one go
        run(sys, 60, temperature=20.0)
        echo(sys)

    assert damper_sends(sys, 1) == [100, _lowest(Config())]
    assert setpoints_sent(sys) == [22, 22, 23]


@MODES
def test_an_ignored_damper_raise_holds_easing_off_for_five_minutes_only(tracker, mode):
    """35 is sent, but the controller ignores it and sends no zone status.
    Room A is then over-served at 30, the lowest setting."""
    sys = make_stuck(damper=30, temperature=22.5, mode=mode, set_point=22.0)
    run(sys, 60, temperature=flip(mode, 22.5))
    assert damper_sends(sys, 1) == [35]

    run(sys, 240, temperature=flip(mode, 20.0))
    assert setpoints_sent(sys) == []
    run(sys, 60, temperature=flip(mode, 20.0))
    assert setpoints_sent(sys) == [flip(mode, 23)]


# A lost connection: the set-point wanted is kept, and sent again if need be


def started_then_dropped(mode, sent_for=60):
    """The aircon turns on at 20 (cooling) and the start sends the average,
    22. The frame is lost, and the connection drops `sent_for` seconds after
    the send, for 5 minutes."""
    sys = make_off(mode, set_point=20)
    report_aircon(sys, power=AcPower.ON)
    run(sys, 60, temperature=22.0)
    run(sys, sent_for - 60, temperature=22.0)
    drop(sys)
    return sys


def drop(sys, seconds=300, temperature=22.0):
    """The connection drops and comes back. No status has arrived since."""
    before = setpoints_sent(sys)
    sys.client.set_connected(False)
    run(sys, seconds, temperature=temperature)
    sys.client.set_connected(True)
    run(sys, 60, temperature=temperature)
    assert setpoints_sent(sys) == before


@MODES
@pytest.mark.parametrize("sent_for, tries", [(60, 1), (300, 3)], ids=["within a minute", "after giving up"])
def test_a_start_lost_with_the_connection_is_sent_again(tracker, mode, sent_for, tries):
    sys = started_then_dropped(mode, sent_for)

    report_status(sys)  # still 20
    run(sys, 60, temperature=22.0)

    assert setpoints_sent(sys) == [22] * (tries + 1)
    assert sys.runner.setpoint.reason.value == "started"
    assert sys.runner.last_move is None  # the first easing-off move still needn't wait


def test_a_drop_between_two_ticks_loses_nothing(tracker):
    sys = make_off(set_point=20)
    report_aircon(sys, power=AcPower.ON)
    run(sys, 60, temperature=22.0)
    sys.client.set_connected(False)
    sys.client.set_connected(True)
    run(sys, 60, temperature=22.0)
    report_status(sys)
    run(sys, 60, temperature=22.0)

    assert setpoints_sent(sys) == [22, 22]


@pytest.mark.parametrize("reported, by_hand", [(22, False), (25, True)])
def test_a_set_point_that_changed_while_the_connection_was_down_is_not_sent_over(tracker, reported, by_hand):
    sys = started_then_dropped(COOLING)

    report_status(sys)
    set_setpoint(sys, reported)
    run(sys, 300, temperature=22.0)

    assert setpoints_sent(sys) == [22]
    assert (sys.runner.last_move is not None) is by_hand


@pytest.mark.parametrize("off", ["switch", "aircon", "mode"])
def test_turning_off_drops_the_set_point_a_lost_connection_kept(tracker, off):
    sys = started_then_dropped(COOLING)
    if off == "switch":
        sys.runner.set_enabled(False)
    report_status(sys)
    if off != "switch":
        report_aircon(sys, **({"power": AcPower.OFF} if off == "aircon" else {"mode": AcMode.FAN}))
    run(sys, 60, temperature=22.0)
    assert sys.runner.known_setpoints == [20]
    if off == "mode":
        report_aircon(sys, mode=AcMode.COOL)
    run(sys, 300, temperature=22.0)

    assert setpoints_sent(sys) == [22]


def test_a_set_point_given_up_long_before_the_drop_is_not_sent_again(tracker):
    """The aircon refused it with the connection up."""
    sys = make_stuck()
    run(sys, WAIT)
    run(sys, 1200)
    assert setpoints_sent(sys) == [23] * 3
    drop(sys, temperature=25.0)
    report_status(sys)
    run(sys, 300)

    assert setpoints_sent(sys) == [23] * 3


@MODES
def test_the_move_after_one_sent_again_waits_from_when_it_went_out(tracker, mode):
    """The aircon only got the move then, so the rooms feel it from then."""
    sys = make_stuck(mode=mode)
    temperature = flip(mode, 25.0)
    run(sys, WAIT, temperature=temperature)
    drop(sys, 600, temperature)
    report_status(sys)
    run(sys, 60, temperature=temperature)
    assert setpoints_sent(sys) == [flip(mode, 23)] * 2
    assert sys.runner.last_move == sys.clock.now

    set_setpoint(sys, flip(mode, 23))
    run(sys, WAIT - 60, temperature=temperature)
    assert setpoints_sent(sys) == [flip(mode, 23)] * 2
    run(sys, 60, temperature=temperature)
    assert setpoints_sent(sys)[2:] == [flip(mode, 22)]


# Moves


@MODES
def test_a_set_point_move_is_sent_once_in_whole_degrees(tracker, mode):
    sys = make_stuck(mode=mode)

    run(sys, WAIT - 60, temperature=flip(mode, 25.0))
    assert setpoints_sent(sys) == []
    run(sys, 60, temperature=flip(mode, 25.0))

    assert sys.client.commands == [("set_setpoint", (flip(mode, 23),))]
    assert type(setpoints_sent(sys)[0]) is int
    advice = sys.runner.setpoint
    assert (advice.current, advice.suggested, advice.change, advice.reason.value) == (
        flip(mode, 24), flip(mode, 23), True, "room_short")


def test_an_echoed_set_point_is_not_sent_again_until_the_next_move(tracker):
    sys = make_stuck()
    run(sys, WAIT)

    set_setpoint(sys, 23)
    run(sys, WAIT - 60)
    assert setpoints_sent(sys) == [23]
    assert (sys.runner.setpoint.current, sys.runner.setpoint.change) == (23, False)

    run(sys, 60)  # the echo didn't start the wait again
    assert setpoints_sent(sys) == [23, 22]


def test_the_sent_set_point_stays_the_desire_while_the_echo_is_pending(tracker):
    sys = make_stuck()
    run(sys, WAIT)

    seen = []
    for _ in range(3):
        run(sys, 10, every=10)  # sensor ticks before the next timer tick
        seen.append((sys.runner.setpoint.suggested, sys.runner.setpoint.change))

    assert seen == [(23, True)] * 3
    assert sys.runner.setpoint.reason.value == "room_short"
    run(sys, 30, every=10)  # a minute after the send, still no echo
    assert setpoints_sent(sys) == [23, 23]


def test_an_unechoed_set_point_is_resent_once_per_tick_then_given_up(tracker, caplog):
    sys = make_stuck()
    run(sys, WAIT)  # sent

    with caplog.at_level(logging.WARNING):
        run(sys, WAIT - 60, every=10)  # never echoed; a tick every 10 s

    assert setpoints_sent(sys) == [23, 23, 23]
    assert len(setpoint_warnings(caplog)) == 1


def test_after_giving_up_the_next_move_is_one_step_from_the_reported_set_point(tracker, caplog):
    """The aircon never took 23 and still reports 24: the next move is 23
    again, one step from 24, not 22."""
    sys = make_stuck()
    run(sys, WAIT)
    run(sys, WAIT - 60)  # 23 sent three times, then given up
    caplog.clear()

    with caplog.at_level(logging.WARNING):
        run(sys, 60)  # the wait after the move is up: the next step

    assert setpoints_sent(sys) == [23, 23, 23, 23]
    assert (sys.runner.setpoint.current, sys.runner.setpoint.suggested) == (24, 23)
    assert setpoint_warnings(caplog) == []


@pytest.mark.parametrize("late", [60, 300], ids=["after a resend", "after giving up"])
def test_a_late_echo_is_not_a_change_by_hand(tracker, late):
    sys = make_stuck()
    run(sys, WAIT)
    moved = sys.clock.now
    run(sys, late)

    set_setpoint(sys, 23)
    run(sys, 60)

    assert sys.runner.last_move == moved
    assert (sys.runner.setpoint.current, sys.runner.setpoint.change) == (23, False)


@MODES
def test_a_set_point_changed_by_hand_is_carried_on_from_after_the_wait(tracker, mode):
    sys = make_stuck(mode=mode)
    temperature = flip(mode, 25.0)
    run(sys, WAIT - 120, temperature=temperature)

    set_setpoint(sys, flip(mode, 21))  # changed on the console
    run(sys, WAIT, temperature=temperature)  # seen 60 seconds in
    assert setpoints_sent(sys) == []
    assert sys.runner.setpoint.reason.value == "holding"

    run(sys, 60, temperature=temperature)
    assert setpoints_sent(sys) == [flip(mode, 20)]


def test_a_set_point_changed_by_hand_while_a_send_is_pending_wins(tracker):
    sys = make_stuck()
    run(sys, WAIT)  # 23 sent, not echoed

    set_setpoint(sys, 25)
    run(sys, WAIT)
    assert setpoints_sent(sys) == [23]
    run(sys, 60)
    assert setpoints_sent(sys) == [23, 24]


@pytest.mark.parametrize("echoed", [True, False])
def test_turning_the_switch_off_leaves_the_set_point_and_dampers_as_they_are(tracker, echoed):
    sys = make_stuck()
    run(sys, WAIT)
    if echoed:
        set_setpoint(sys, 23)
        run(sys, 60)

    sys.runner.set_enabled(False)
    run(sys, 2 * WAIT)

    assert sys.client.commands == [("set_setpoint", (23,))]


@pytest.mark.parametrize("pause", ["disconnected", "aircon_off", "dry", "stale", "reconnect"])
def test_no_set_point_is_sent_while_paused_or_waiting_for_status(tracker, pause):
    sys = make_stuck()
    temperature = 25.0
    if pause == "disconnected":
        sys.client.set_connected(False)
    elif pause == "aircon_off":
        sys.client.aircons_by_id[0].status.power = AcPower.OFF
    elif pause == "dry":
        sys.client.aircons_by_id[0].status.mode = AcMode.DRY
    elif pause == "stale":
        temperature = "unavailable"
    else:
        sys.client.set_connected(False)
        sys.client.set_connected(True)  # no fresh status after it

    run(sys, 3 * WAIT, temperature=temperature)

    assert setpoints_sent(sys) == []


# The maintainer's process flow: dampers first, then the set-point


@pytest.mark.parametrize("damper, sent", [(95, []), (100, [23])])
def test_no_set_point_move_while_the_short_rooms_damper_is_below_100(tracker, damper, sent):
    sys = make_stuck(damper=damper)

    run(sys, 2 * WAIT - 60)

    assert setpoints_sent(sys)[:1] == sent


# The limits follow the average target (#110)


def at_target(target):
    return Settings(config=Config(), zones={1: ZoneSettings(sensor=ROOM_A, target=target)})


def test_a_target_change_moves_the_limits(tracker):
    """At 19, the limit for a target of 22, a push waits for a lower target."""
    sys = make_stuck(set_point=19.0)
    run(sys, WAIT)
    assert (setpoints_sent(sys), sys.runner.setpoint.reason.value) == ([], "at_limit")

    sys.runner.update_settings(at_target(21.0))
    assert sys.runner.average == 21
    run(sys, WAIT - 60)
    assert setpoints_sent(sys) == []  # the new target restarts the room's watch
    run(sys, 60)
    assert setpoints_sent(sys) == [18]


def test_a_set_point_still_being_sent_past_the_new_limits_is_dropped(tracker):
    sys = make_stuck()
    run(sys, WAIT)  # 23 sent, not echoed
    sys.runner.update_settings(at_target(27.0))  # now 24 to 30

    run(sys, 300, temperature=27.0)

    assert setpoints_sent(sys) == [23]


# Restart


def _restored_with(switch, state, extra):
    async def last_extra():
        return None if extra is None else ha_restore_state.RestoredExtraData(extra)

    switch.async_get_last_extra_data = last_extra
    _restored(switch, SimpleNamespace(state=state))


def test_the_switch_saves_when_the_set_point_last_moved(tracker):
    sys = make_stuck()
    switch = switch_platform.RoomControlSwitch(sys.runner)
    assert switch.extra_restore_state_data.as_dict() == {"moved": None, "setpoints": [24], "spill": []}

    run(sys, WAIT)  # 23 sent, not echoed: the aircon may show either after a restart
    assert switch.extra_restore_state_data.as_dict() == {"moved": START + WAIT, "setpoints": [24, 23], "spill": []}

    set_setpoint(sys, 23)
    run(sys, 60)
    assert switch.extra_restore_state_data.as_dict() == {"moved": START + WAIT, "setpoints": [23], "spill": []}


def restarted(saved, state="on", **kwargs):
    """Home Assistant back up, with a room over-served at the lowest setting:
    easing off is due as soon as there is no wait."""
    sys = make_system(**kwargs)
    sys.client.groups_by_id[1].status.damp = _lowest(Config())
    sys.states.set(ROOM_A, 20.0)
    sys.runner.start()
    _restored_with(switch_platform.RoomControlSwitch(sys.runner), state, saved)
    report_status(sys)
    return sys


def test_after_a_restart_the_wait_carries_on(tracker):
    sys = restarted({"moved": START - WAIT + 600, "spill": []})

    run(sys, 540, temperature=20.0)
    assert setpoints_sent(sys) == []
    run(sys, 60, temperature=20.0)
    assert setpoints_sent(sys) == [25]


@pytest.mark.parametrize("reported, by_hand", [(24, False), (23, False), (22, True)])
@pytest.mark.parametrize("moved", [None, START - WAIT])
def test_a_set_point_changed_by_hand_during_a_restart_starts_the_wait(tracker, reported, by_hand, moved):
    """24 was reported last, and 23 sent just before the restart: neither is
    a change by hand."""
    sys = restarted({"moved": moved, "setpoints": [24, 23], "spill": []}, set_point=float(reported))
    assert sys.runner.last_move == (START if by_hand else moved)

    run(sys, WAIT - 60, temperature=20.0)
    assert (setpoints_sent(sys) == []) is by_hand
    run(sys, 60, temperature=20.0)
    assert setpoints_sent(sys)[0] == reported + 1


@pytest.mark.parametrize("saved", [
    None, {}, {"moved": None}, {"moved": "1000"}, {"moved": True}, {"moved": float("nan")}, {"moved": START + 60},
    {"setpoints": None}, {"setpoints": []}, {"setpoints": 23}, {"setpoints": ["23"]}, {"setpoints": [True]},
    {"baseline": 24, "setpoint": 23, "sent": None, "restore": 24, "spill": []},  # saved by an older version
])
def test_missing_bad_or_old_saved_data_is_ignored(tracker, saved):
    sys = restarted(saved)

    assert sys.runner.last_move is None
    run(sys, 60, temperature=20.0)
    assert setpoints_sent(sys) == [25]


def test_restored_off_with_old_saved_data_sends_nothing(tracker):
    """An older version may have saved a baseline still to go back to."""
    sys = restarted({"baseline": 24, "setpoint": 24, "sent": 23, "restore": 24}, state="off", set_point=23.0)
    run(sys, 600, temperature=20.0)

    assert sys.client.commands == []


def test_a_restored_switch_sends_no_set_point_before_a_status_arrives(tracker):
    sys = make_system()
    sys.client.groups_by_id[1].status.damp = 100
    sys.states.set(ROOM_A, 25.0)
    sys.runner.start()
    _restored(switch_platform.RoomControlSwitch(sys.runner), SimpleNamespace(state="on"))

    run(sys, 2 * WAIT)
    assert setpoints_sent(sys) == []

    report_status(sys)
    run(sys, 60)
    assert setpoints_sent(sys) == [23]


# A failed set-point send


def test_a_failed_set_point_send_raises_nothing_and_is_tried_on_a_later_tick(tracker):
    sys = make_stuck()
    sys.client.fail_sends = True

    run(sys, WAIT)
    run(sys, 30, every=10)
    assert setpoints_sent(sys) == [23]
    run(sys, 30, every=10)

    assert setpoints_sent(sys) == [23, 23]


# Issue #86: the off target sensor


def off_target(sys):
    return sensor_platform.RoomControlOffTarget(sys.runner, sys.client.groups_by_id[1])


def test_the_off_target_sensor_identity_and_unit(tracker):
    sensor = off_target(make_system())

    assert (sensor.unique_id, sensor.name) == (
        "at2plus_group_1_room_control_off_target", "Room A off target")
    assert sensor.native_unit_of_measurement == "°C"
    assert sensor.state_class == "measurement"
    # A temperature device class would have Home Assistant convert the
    # difference as if it were a temperature: 1 °C would show as 33.8 °F.
    assert getattr(sensor, "device_class", None) is None
    assert sensor.device_info == AIRCON_DEVICE


@pytest.mark.parametrize("room, target, expected", [
    (23.7, 22.0, 1.7),   # warmer than target: positive
    (20.8, 22.0, -1.2),  # cooler than target: negative
    (22.26, 22.0, 0.3),  # rounded to 0.1 °C
    (22.0, 22.0, 0.0),
])
def test_off_target_is_room_temperature_minus_target(tracker, room, target, expected):
    sys = make_system(zones={1: ZoneSettings(sensor=ROOM_A, target=target)})
    sys.states.set(ROOM_A, room)
    sensor = off_target(sys)

    sys.runner.tick()

    assert sensor.available is True
    assert sensor.native_value == expected


def test_off_target_just_under_the_target_reads_zero_not_minus_zero(tracker):
    sys = make_system()
    sys.states.set(ROOM_A, 21.96)
    sensor = off_target(sys)

    sys.runner.tick()

    assert str(sensor.native_value) == "0.0"


def test_off_target_keeps_its_sign_when_heating(tracker):
    sys = make_system(mode=AcMode.HEAT)
    sys.states.set(ROOM_A, 23.0)
    sensor = off_target(sys)

    sys.runner.tick()

    assert sensor.native_value == 1.0


def test_off_target_follows_a_room_sensor_change(tracker):
    sys = make_system()
    sys.runner.start()
    sensor = off_target(sys)
    writes = added(sensor)

    sys.clock.now += 5
    sys.states.set(ROOM_A, 24.5)
    tracker.fire_state(ROOM_A)

    assert writes == [2.5]


def test_off_target_follows_the_timer(tracker):
    sys = make_system()
    sys.runner.start()
    sensor = off_target(sys)
    writes = added(sensor)

    sys.clock.now += 60
    sys.states.set(ROOM_A, 21.0)  # no state event: only the timer sees it
    tracker.fire_timer()

    assert writes == [-1.0]


def test_off_target_follows_a_target_change(tracker):
    sys = make_system()
    sys.states.set(ROOM_A, 23.0)
    sensor = off_target(sys)
    sys.runner.tick()
    assert sensor.native_value == 1.0

    sys.runner.update_settings(Settings(zones={1: ZoneSettings(sensor=ROOM_A, target=24.5)}))

    assert sensor.native_value == -1.5


@pytest.mark.parametrize("pause", ["switch on", "aircon off", "zone off", "unserved mode", "disconnected"])
def test_off_target_shows_whatever_room_control_is_doing(tracker, pause):
    """Only the room sensor makes it unavailable: the switch, the aircon
    and the zone being off or paused don't."""
    sys = make_system(mode=AcMode.DRY if pause == "unserved mode" else AcMode.COOL,
                      power=AcPower.OFF if pause == "aircon off" else AcPower.ON)
    if pause == "switch on":
        sys.runner.set_enabled(True)
    if pause == "zone off":
        sys.client.groups_by_id[1].status.power = GroupPower.OFF
    if pause == "disconnected":
        sys.client.connected = False
    sys.states.set(ROOM_A, 23.0)
    sensor = off_target(sys)

    sys.runner.tick()

    assert (sensor.available, sensor.native_value) == (True, 1.0)


def test_off_target_shows_during_a_manual_hold(tracker):
    sys = make_active()
    sys.runner.tick()
    set_damper(sys, 1, 70)  # changed on the console: the zone is held
    sys.states.set(ROOM_A, 23.0)
    sensor = off_target(sys)

    sys.runner.tick()

    assert sys.runner.zones[1].reason.value == "manual_hold"
    assert (sensor.available, sensor.native_value) == (True, 1.0)


@pytest.mark.parametrize("value, age", [
    ("unavailable", 0.0), ("unknown", 0.0), ("nan", 0.0), ("not a number", 0.0),
    (23.0, 7 * 3600),  # stale: older than the default 6 hours
])
def test_off_target_is_unavailable_while_the_room_sensor_is_not_usable(tracker, value, age):
    sys = make_system()
    sys.states.set(ROOM_A, value, age=age)
    sensor = off_target(sys)

    sys.runner.tick()

    assert (sensor.available, sensor.native_value) == (False, None)


def test_off_target_is_unavailable_while_the_room_sensor_is_missing(tracker):
    sys = make_system()
    sys.states._states.clear()
    sensor = off_target(sys)

    sys.runner.tick()

    assert sensor.available is False


def test_off_target_uses_the_stale_time_set_in_the_options(tracker):
    sys = make_system(config=tuned(stale_after=600.0))
    sys.states.set(ROOM_A, 23.0, age=700)
    sensor = off_target(sys)

    sys.runner.tick()

    assert sensor.available is False


def test_off_target_recovers_when_the_room_sensor_does(tracker):
    sys = make_system()
    sys.states.set(ROOM_A, "unavailable")
    sensor = off_target(sys)
    sys.runner.tick()
    assert sensor.available is False

    sys.states.set(ROOM_A, 22.4)
    sys.runner.tick()

    assert (sensor.available, sensor.native_value) == (True, 0.4)
