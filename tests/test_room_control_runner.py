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
"""
import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from airtouch2.protocol.at2plus.enums import AcMode, AcPower, GroupPower

import custom_components.airtouch2plus as integration
from custom_components.airtouch2plus import room_control_runner as runner_module
from custom_components.airtouch2plus import sensor as sensor_platform
from custom_components.airtouch2plus import switch as switch_platform
from custom_components.airtouch2plus.room_control import Settings, ZoneSettings
from custom_components.airtouch2plus.room_control_runner import RoomControlRunner

AIRCON_DEVICE = {"identifiers": {("airtouch2plus", "at2plus_ac_0")}}
ROOM_A = "sensor.test_room_a_temperature"
ROOM_B = "sensor.test_room_b_temperature"
START = 1_000_000.0


# Fakes


class FakeClient:
    """Every method that would send something records it in `commands`."""

    def __init__(self, connected=True):
        self.connected = connected
        self.commands = []
        self.aircons_by_id = {}
        self.groups_by_id = {}

    async def send(self, message):
        self.commands.append(("send", message))

    async def activate_favourite(self, favourite_id):
        self.commands.append(("activate_favourite", favourite_id))


class _Commands:
    """Command methods record the call itself, so an un-awaited call counts too."""

    COMMANDS = ()

    def __getattr__(self, name):
        if name in self.COMMANDS:
            return lambda *args, **kwargs: self._client.commands.append((name, args))
        raise AttributeError(name)


class FakeAircon(_Commands):
    COMMANDS = ("turn_on", "turn_off", "toggle", "set_mode", "set_fan_speed", "set_setpoint")

    def __init__(self, client, power=AcPower.ON, mode=AcMode.COOL, set_point=24.0):
        self._client = client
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


def make_system(zones=None, **aircon):
    """Zone 1 (Room A) is controlled; zone 2 (Room B) is on, uncontrolled, at
    100% so the airflow floor stays out of the way unless a test wants it."""
    clock = Clock()
    client = FakeClient()
    FakeAircon(client, **aircon)
    FakeGroup(client, 1, "Room A", damp=50)
    FakeGroup(client, 2, "Room B", damp=100)
    states = FakeStates(clock)
    states.set(ROOM_A, 22.0)
    hass = SimpleNamespace(states=states)
    settings = Settings(zones=zones if zones is not None else {1: ZoneSettings(sensor=ROOM_A, target=22.0)})
    runner = RoomControlRunner(hass, client, settings, clock=clock)
    return SimpleNamespace(clock=clock, client=client, states=states, hass=hass, runner=runner)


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
    sys.states.set(ROOM_A, 25.0, age=3600)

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
    sys = make_system()
    sys.runner.set_enabled(True)
    sys.states.set(ROOM_A, 22.0, age=3600)
    sys.states.get(ROOM_A).last_reported = datetime.fromtimestamp(sys.clock.now, timezone.utc)

    sys.runner.tick()

    assert sys.runner.status == "advisory"


@pytest.mark.parametrize(("mode", "status", "reason"), [
    (AcMode.COOL, "advisory", None),
    (AcMode.AUTO_COOL, "advisory", None),
    (AcMode.HEAT, "advisory", None),
    (AcMode.AUTO_HEAT, "advisory", None),
    (AcMode.AUTO, "paused", "mode_not_served"),
    (AcMode.DRY, "paused", "mode_not_served"),
    (AcMode.FAN, "paused", "mode_not_served"),
])
def test_the_aircon_mode_decides_whether_room_control_serves(tracker, mode, status, reason):
    sys = make_system(mode=mode)

    sys.runner.set_enabled(True)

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


def test_room_control_reads_advisory_when_switched_on(tracker):
    sys = make_system()

    sys.runner.set_enabled(True)

    assert sensor_platform.RoomControlStatus(sys.runner).native_value == "advisory"


def test_suggestions_are_computed_with_the_switch_off(tracker):
    sys = make_system()
    sys.states.set(ROOM_A, 25.0)

    sys.runner.tick()

    damper = sensor_platform.RoomControlSuggestedDamper(sys.runner, sys.client.groups_by_id[1])
    assert sensor_platform.RoomControlStatus(sys.runner).native_value == "off"
    assert damper.native_value > 50
    assert damper.extra_state_attributes["change_suggested"] is True


def _short_room(sys):
    """Room A, damper fully open, stays 3 °C too warm past the short time."""
    sys.client.groups_by_id[1].status.damp = 100
    sys.states.set(ROOM_A, 25.0)
    sys.runner.set_enabled(True)
    sys.clock.now += 1200
    sys.states.set(ROOM_A, 25.0)
    sys.runner.tick()


def test_the_suggested_set_point_follows_the_supervisor(tracker):
    sys = make_system()

    _short_room(sys)

    setpoint = sensor_platform.RoomControlSuggestedSetpoint(sys.runner)
    assert setpoint.native_value == 23
    assert setpoint.extra_state_attributes["change_suggested"] is True
    assert setpoint.extra_state_attributes["reason"] == "room_short"


def test_an_unapplied_set_point_suggestion_stays_across_ticks(tracker):
    """Nothing is applied in advisory mode, so the suggestion must not drop
    back to the current set-point while the room stays short."""
    sys = make_system()
    _short_room(sys)

    seen = []
    for _ in range(5):
        sys.clock.now += 60
        sys.states.set(ROOM_A, 25.0)
        sys.runner.tick()
        seen.append((sys.runner.setpoint.suggested, sys.runner.setpoint.change,
                     sys.runner.setpoint.reason.value))

    assert seen == [(23, True, "room_short")] * 5


def test_a_second_short_room_is_timed_from_when_it_went_short(tracker):
    """Room A is short from minute 0, Room B from minute 25, and Room A
    recovers at minute 60. Nothing is applied. Room B has been short for the
    short time from minute 45, so the suggestion must not drop to holding
    when Room A recovers."""
    sys = make_system(zones={1: ZoneSettings(sensor=ROOM_A, target=22.0),
                             2: ZoneSettings(sensor=ROOM_B, target=22.0)})
    sys.client.groups_by_id[1].status.damp = 100
    sys.runner.set_enabled(True)

    seen = {}
    for minute in range(81):
        sys.states.set(ROOM_A, 25.0 if minute < 60 else 22.0)
        sys.states.set(ROOM_B, 25.0 if minute >= 25 else 22.0)
        sys.runner.tick()
        seen[minute] = (sys.runner.setpoint.suggested, sys.runner.setpoint.reason.value)
        sys.clock.now += 60

    assert {m: seen[m] for m in range(20, 81)} == {m: (23, "room_short") for m in range(20, 81)}


def _apply_suggestion_later(sys):
    """Suggest 23, then the user sets 23 a few minutes later."""
    _short_room(sys)
    for _ in range(3):
        sys.clock.now += 60
        sys.states.set(ROOM_A, 25.0)
        sys.runner.tick()
    sys.client.aircons_by_id[0].status.set_point = 23.0
    sys.clock.now += 60
    sys.states.set(ROOM_A, 25.0)
    sys.runner.tick()


def test_applying_a_suggested_set_point_later_keeps_the_baseline(tracker):
    sys = make_system(set_point=24.0)

    _apply_suggestion_later(sys)

    assert sys.runner.baseline == 24


def test_applying_a_suggested_set_point_restarts_the_wait(tracker):
    """Once applied, the next move waits a full short time from the change,
    as it would if room control had made it."""
    sys = make_system(set_point=24.0)
    _apply_suggestion_later(sys)

    sys.clock.now += 1200 - 4 * 60  # short time since the suggestion, not since it was applied
    sys.states.set(ROOM_A, 25.0)
    sys.runner.tick()

    assert (sys.runner.setpoint.suggested, sys.runner.setpoint.change) == (23, False)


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


# Baseline


def test_the_baseline_is_the_set_point_when_room_control_is_switched_on(tracker):
    sys = make_system(set_point=24.0)
    sys.runner.tick()
    sys.client.aircons_by_id[0].status.set_point = 26.0  # changed while room control was off
    sys.runner.tick()

    sys.runner.set_enabled(True)

    assert sys.runner.baseline == 26


def test_switching_on_takes_the_set_point_even_when_it_matches_a_suggestion(tracker):
    sys = make_system(set_point=24.0)
    sys.client.groups_by_id[1].status.damp = 100
    sys.states.set(ROOM_A, 25.0)
    sys.runner.tick()
    sys.clock.now += 1200
    sys.states.set(ROOM_A, 25.0)
    sys.runner.tick()
    assert sys.runner.setpoint.suggested == 23  # suggested with the switch off

    sys.client.aircons_by_id[0].status.set_point = 23.0
    sys.runner.tick()
    sys.runner.set_enabled(True)

    assert sys.runner.baseline == 23


def test_a_manual_set_point_change_becomes_the_new_baseline(tracker):
    sys = make_system(set_point=24.0)
    sys.runner.set_enabled(True)

    sys.client.aircons_by_id[0].status.set_point = 22.0
    sys.runner.tick()

    assert sys.runner.baseline == 22


def test_a_manual_set_point_change_while_a_suggestion_shows_becomes_the_baseline(tracker):
    sys = make_system(set_point=24.0)
    _short_room(sys)
    assert (sys.runner.setpoint.suggested, sys.runner.setpoint.change) == (23, True)

    sys.client.aircons_by_id[0].status.set_point = 26.0  # not the suggested 23
    sys.clock.now += 60
    sys.states.set(ROOM_A, 25.0)
    sys.runner.tick()

    assert sys.runner.baseline == 26


def test_a_set_point_change_the_logic_suggested_keeps_the_baseline(tracker):
    sys = make_system(set_point=24.0)
    _short_room(sys)
    assert sys.runner.setpoint.suggested == 23

    sys.client.aircons_by_id[0].status.set_point = 23.0
    sys.clock.now += 60
    sys.runner.tick()

    assert sys.runner.baseline == 24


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


# AC4: no command reaches the client


@pytest.mark.parametrize("enabled", [False, True])
def test_no_command_reaches_the_client(tracker, enabled):
    sys = make_system()
    sys.runner.start()
    sys.runner.set_enabled(enabled)
    for temperature in (25.0, 18.0, 26.0, 22.0):
        sys.clock.now += 400
        sys.states.set(ROOM_A, temperature)
        tracker.fire_state(ROOM_A)
        tracker.fire_timer()
    sys.client.aircons_by_id[0].status.set_point = 21.0
    tracker.fire_timer()
    sys.runner.set_enabled(not enabled)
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
    assert sys.runner.status == "advisory"


def test_the_switch_comes_back_off_after_a_restart(tracker):
    sys = make_system()
    switch = switch_platform.RoomControlSwitch(sys.runner)

    _restored(switch, SimpleNamespace(state="off"))

    assert switch.is_on is False


def test_turning_the_switch_on_and_off_changes_only_the_status(tracker):
    sys = make_system()
    switch = switch_platform.RoomControlSwitch(sys.runner)

    asyncio.run(switch.async_turn_on())
    assert (switch.is_on, sys.runner.status) == (True, "advisory")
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


def test_sensor_setup_adds_a_suggested_damper_for_controlled_zones_only(tracker):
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


def test_status_sensor_disambiguates_same_named_zones(tracker):
    sys = make_system(zones={
        1: ZoneSettings(sensor=ROOM_A, target=22.0),
        2: ZoneSettings(sensor=ROOM_B, target=22.0),
    })
    sys.client.groups_by_id[2].name = "Room A"
    sys.states.set(ROOM_A, 25.0)
    sys.states.set(ROOM_B, 21.0)
    sys.runner.set_enabled(True)

    zones = sensor_platform.RoomControlStatus(sys.runner).extra_state_attributes["zones"]
    assert set(zones.keys()) == {"Room A (1)", "Room A (2)"}
    assert zones["Room A (1)"]["suggested_damper"] == sys.runner.zones[1].suggested
    assert zones["Room A (2)"]["suggested_damper"] == sys.runner.zones[2].suggested
