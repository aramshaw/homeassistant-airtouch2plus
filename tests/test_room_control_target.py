"""Issue #54: a target temperature number for each controlled zone.

Zones, sensor entity IDs and temperatures here are made up. The control logic
is tested in test_room_control.py; these tests cover the entity and the
options update listener.

AC1 "a controlled zone has a target number showing its saved target; zones without a sensor have none"
    -> unit (number platform setup and entity through the stubs)
AC2 "setting the number changes the target the next suggestion uses, without a reload" -> unit (entity, update listener, runner)
AC3 "after setting it, the options hold the new target, and it survives a restart" -> unit (options, a runner rebuilt from them)
AC4 "a change in the options screen shows on the number" -> unit (update listener, entity state write)
AC5 "changing anything other than zone targets still reloads" -> unit (update listener)
AC6 "existing unique IDs unchanged; the new one listed in CLAUDE.md" -> existing entity tests + unit (new ID); CLAUDE.md: no test (docs)
AC7 "MANUAL: change a target from a dashboard on the real system" -> MANUAL
AC8 "gate passes" -> the gate itself
"""
import asyncio
import copy
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from airtouch2.protocol.at2plus.enums import AcMode, AcPower, GroupPower

import custom_components.airtouch2plus as integration
from custom_components.airtouch2plus import config_flow
from custom_components.airtouch2plus import number as number_platform
from custom_components.airtouch2plus.const import CONF_SENSOR, CONF_TARGET, CONF_ZONES
from custom_components.airtouch2plus.room_control import config_from_options
from custom_components.airtouch2plus.room_control_runner import RoomControlRunner

AIRCON_DEVICE = {"identifiers": {("airtouch2plus", "at2plus_ac_0")}}
ROOM_A = "sensor.test_room_a_temperature"
ROOM_B = "sensor.test_room_b_temperature"
NOW = 1_000_000.0

# Zone 1 (Room A) is controlled; zone 2 (Room B) has a target but no sensor.
OPTIONS = {
    CONF_ZONES: {
        "1": {CONF_SENSOR: ROOM_A, CONF_TARGET: 22.0},
        "2": {CONF_TARGET: 21.0},
    },
    "kp_cool": 10.0,
    "manual_hold": 60,
}


class FakeConfigEntries:
    """HA's config entries manager: updates options, records reloads."""

    def __init__(self):
        self.reloads = []

    def async_update_entry(self, entry, *, options):
        changed = options != entry.options
        entry.options = options
        return changed

    async def async_reload(self, entry_id):
        self.reloads.append(entry_id)


class FakeStates:
    def __init__(self):
        self._states = {}

    def set(self, entity_id, value):
        when = datetime.fromtimestamp(NOW, timezone.utc)
        self._states[entity_id] = SimpleNamespace(state=str(value), last_updated=when, last_reported=when)

    def get(self, entity_id):
        return self._states.get(entity_id)


def make_system(options=OPTIONS):
    options = copy.deepcopy(options)
    client = SimpleNamespace(connected=True, aircons_by_id={}, groups_by_id={})
    client.aircons_by_id[0] = SimpleNamespace(
        status=SimpleNamespace(id=0, power=AcPower.ON, mode=AcMode.COOL, set_point=24.0),
        is_on=lambda: True,
    )
    for zone_id, name, damp in ((1, "Room A", 50), (2, "Room B", 100)):
        client.groups_by_id[zone_id] = SimpleNamespace(
            name=name, status=SimpleNamespace(id=zone_id, power=GroupPower.ON, damp=damp),
            is_on=lambda: True, _client=client,
        )
    states = FakeStates()
    states.set(ROOM_A, 22.0)
    hass = SimpleNamespace(
        states=states, config_entries=FakeConfigEntries(), data={"airtouch2plus": {"e1": client}})
    entry = SimpleNamespace(entry_id="e1", options=options)
    entry.runtime_data = RoomControlRunner(hass, client, config_from_options(options), clock=lambda: NOW)
    return SimpleNamespace(hass=hass, client=client, states=states, entry=entry, runner=entry.runtime_data)


def target_number(sys, zone_id=1):
    number = number_platform.RoomControlTarget(sys.entry, sys.client.groups_by_id[zone_id])
    number.hass = sys.hass
    return number


def added(entity):
    """Run async_added_to_hass, recording each state write."""
    writes = []
    entity.async_write_ha_state = lambda: writes.append(entity.native_value)
    asyncio.run(entity.async_added_to_hass())
    return writes


def options_saved(sys, options):
    """What HA does when options are saved: store them, then call the update listener."""
    sys.entry.options = options
    asyncio.run(integration._async_options_updated(sys.hass, sys.entry))


def with_target(options, zone_id, target):
    zones = {key: dict(zone) for key, zone in options[CONF_ZONES].items()}
    zones[str(zone_id)][CONF_TARGET] = target
    return {**options, CONF_ZONES: zones}


# AC1


def test_number_setup_adds_a_target_for_controlled_zones_only():
    sys = make_system()
    entities = []

    asyncio.run(number_platform.async_setup_entry(sys.hass, sys.entry, entities.extend))

    assert sorted(e.unique_id for e in entities) == [
        "at2plus_group_1_damper",
        "at2plus_group_1_room_control_target",
        "at2plus_group_2_damper",
    ]


def test_the_target_number_shows_the_saved_target():
    sys = make_system(with_target(OPTIONS, 1, 23.5))

    assert target_number(sys).native_value == 23.5


def test_the_target_number_identity_and_range():
    number = target_number(make_system())

    assert (number.unique_id, number.name, number.native_unit_of_measurement) == (
        "at2plus_group_1_room_control_target", "Room A target temperature", "°C")
    assert number.device_info == AIRCON_DEVICE
    assert number.mode == "box"
    # The same range as the options screen's target field.
    screen = config_flow.TARGET_SELECTOR.config
    assert (number.native_min_value, number.native_max_value, number.native_step) == (
        screen["min"], screen["max"], screen["step"])


# AC2 and AC3


def test_setting_the_number_writes_the_target_into_the_options():
    sys = make_system()
    before = sys.entry.options

    asyncio.run(target_number(sys).async_set_native_value(20.0))

    assert sys.entry.options == with_target(OPTIONS, 1, 20.0)
    assert before == OPTIONS  # left as it was, so HA sees the new options as a change


def test_setting_the_number_changes_the_next_suggestion_without_a_reload():
    sys = make_system()  # Room A at 22 °C, target 22: in the deadband
    sys.runner.tick()
    assert sys.runner.zones[1].change is False

    asyncio.run(target_number(sys).async_set_native_value(20.0))
    asyncio.run(integration._async_options_updated(sys.hass, sys.entry))

    assert sys.hass.config_entries.reloads == []
    assert sys.runner.settings.zones[1].target == 20.0
    # Cooling, now 2 °C over target: the suggestion opens the damper.
    assert sys.runner.zones[1].change is True
    assert sys.runner.zones[1].suggested > 50


def test_a_set_target_survives_a_restart():
    sys = make_system()
    asyncio.run(target_number(sys).async_set_native_value(24.5))

    # Setup builds room control from the stored options.
    restarted = make_system(sys.entry.options)

    assert target_number(restarted).native_value == 24.5
    assert config_from_options(sys.entry.options).zones[1].target == 24.5


# AC4


def test_a_target_changed_in_the_options_screen_shows_on_the_number():
    sys = make_system()
    number = target_number(sys)
    writes = added(number)

    options_saved(sys, with_target(OPTIONS, 1, 19.5))

    assert sys.hass.config_entries.reloads == []
    assert number.native_value == 19.5
    assert writes and writes[-1] == 19.5


# AC5


@pytest.mark.parametrize("change", [
    "sensor_changed", "sensor_removed", "tuning_changed", "manual_hold_changed", "target_and_tuning",
])
def test_changing_anything_but_zone_targets_reloads(change):
    sys = make_system()
    options = {**OPTIONS, CONF_ZONES: {key: dict(zone) for key, zone in OPTIONS[CONF_ZONES].items()}}
    if change == "sensor_changed":
        options[CONF_ZONES]["1"][CONF_SENSOR] = ROOM_B
    elif change == "sensor_removed":
        del options[CONF_ZONES]["1"][CONF_SENSOR]
    elif change == "tuning_changed":
        options["kp_cool"] = 12.0
    elif change == "manual_hold_changed":
        options["manual_hold"] = 30
    else:
        options = with_target({**options, "kp_cool": 12.0}, 1, 20.0)

    options_saved(sys, options)

    assert sys.hass.config_entries.reloads == ["e1"]


def test_a_target_change_on_a_zone_without_a_sensor_needs_no_reload():
    sys = make_system()

    options_saved(sys, with_target(OPTIONS, 2, 23.0))

    assert sys.hass.config_entries.reloads == []
    assert sys.runner.settings.zones[2].target == 23.0


def test_an_update_with_the_options_unchanged_still_reloads():
    """HA calls the listener for any entry change (data, title): reload as before."""
    sys = make_system()

    options_saved(sys, dict(OPTIONS))

    assert sys.hass.config_entries.reloads == ["e1"]
