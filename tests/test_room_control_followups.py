"""Issue #56: room control follow-ups from the #54 review.

All zones, entity IDs and sensors here are made up.

AC1 "the sensor.py comment matches the reload rule" -> no test (comment)
AC2 "clearing a zone's sensor removes its room control entities, others untouched"
    -> unit (setup through the stand-ins, fake entity registry)
AC3 "a target changed while the zones form is open survives an unedited save; an edit wins"
    -> unit (options flow through the stand-ins)
AC4 "no other unique ID changes" -> unit (only the two room control patterns are removed)
AC5 "gate passes" -> the gate itself
AC6 "a target changed while the tuning page is open survives; an edited target is saved as typed"
    -> unit (options flow through the stand-ins)

Issue #86 AC5 "clearing a zone's sensor removes its off target sensor" -> unit (same fake registry)
"""
import asyncio
from types import SimpleNamespace

import custom_components.airtouch2plus as integration
from dataclasses import fields

from custom_components.airtouch2plus import config_flow
from custom_components.airtouch2plus.const import (
    CONF_MANUAL_HOLD,
    CONF_SENSOR,
    CONF_TARGET,
    CONF_ZONES,
    DOMAIN,
)
from custom_components.airtouch2plus.room_control import Config


def group(zone_id, name):
    return SimpleNamespace(status=SimpleNamespace(id=zone_id), name=name)


GROUPS = {0: group(0, "Lounge"), 1: group(1, "Study"), 2: group(2, None)}


def options_flow(options):
    entry = SimpleNamespace(entry_id="e1", data={"host": "192.0.2.1"}, options=options)
    hass = SimpleNamespace(
        data={DOMAIN: {"e1": SimpleNamespace(groups_by_id=GROUPS)}},
        config_entries=SimpleNamespace(
            async_get_known_entry=lambda entry_id: entry if entry_id == "e1" else None
        ),
    )
    flow = config_flow.ConfigFlow.async_get_options_flow(entry)
    flow.hass = hass
    flow.handler = "e1"
    return flow


def run(coro):
    return asyncio.run(coro)


def tuning_input():
    values = {f.name: getattr(Config(), f.name) for f in fields(Config)}
    values[CONF_MANUAL_HOLD] = 60
    return values


# AC2 and AC4


class FakeRegistry:
    def __init__(self, entries):
        # Like HA's registry: one store holding every config entry's entities.
        self.entities = {
            f"x.{unique_id}": SimpleNamespace(
                entity_id=f"x.{unique_id}", unique_id=unique_id, config_entry_id=config_entry_id
            )
            for config_entry_id, unique_ids in entries.items()
            for unique_id in unique_ids
        }
        self.removed = []

    def async_get(self, hass):
        return self

    def entries_for(self, registry, config_entry_id):
        return [e for e in self.entities.values() if e.config_entry_id == config_entry_id]

    def async_remove(self, entity_id):
        self.removed.append(entity_id)


class FakeClient:
    def __init__(self, host):
        self.aircons_by_id = {0: SimpleNamespace(wait_until_ready=self._ready, status=None)}
        self.groups_by_id = {0: object(), 1: object(), 2: object()}

    async def _ready(self):
        pass

    def add_connection_callback(self, callback):
        return lambda: None

    async def connect(self):
        return True

    def run(self):
        pass

    async def wait_for_ac(self):
        pass

    async def stop(self):
        pass


def setup_with_registry(monkeypatch, options, entries=None, registry=None):
    registry = registry or FakeRegistry(entries or {})
    monkeypatch.setattr(integration, "At2PlusClient", FakeClient)
    monkeypatch.setattr(integration, "migrate_zone_devices", lambda *args: None)
    monkeypatch.setattr(
        integration, "er",
        SimpleNamespace(async_get=registry.async_get, async_entries_for_config_entry=registry.entries_for,
                        async_entries_for_device=lambda *a, **k: []),
    )

    async def forward(entry, platforms):
        pass

    hass = SimpleNamespace(data={}, config_entries=SimpleNamespace(async_forward_entry_setups=forward))
    entry = SimpleNamespace(
        entry_id="e1", data={"host": "192.0.2.1"}, options=options,
        add_update_listener=lambda listener: None, async_on_unload=lambda func: None,
    )
    assert asyncio.run(integration.async_setup_entry(hass, entry)) is True
    return registry


ROOM_CONTROL_ENTITIES = [
    "at2plus_group_0_room_control_damper", "at2plus_group_0_room_control_target",
    "at2plus_group_1_room_control_damper", "at2plus_group_1_room_control_target",
    "at2plus_group_1_damper",
    "at2plus_group_1",
    "at2plus_ac_0_room_control",
    "at2plus_ac_0_room_control_setpoint",
    "at2plus_ac_0_room_control_status",
    "at2plus_console_0_temperature",
]


def test_setup_removes_room_control_entities_of_zones_no_longer_controlled(monkeypatch):
    options = {CONF_ZONES: {"0": {CONF_SENSOR: "sensor.made_up_a", CONF_TARGET: 21.0}, "1": {CONF_TARGET: 22.0}}}

    registry = setup_with_registry(monkeypatch, options, {"e1": ROOM_CONTROL_ENTITIES})

    assert sorted(registry.removed) == [
        "x.at2plus_group_1_room_control_damper", "x.at2plus_group_1_room_control_target",
    ]


def test_setup_removes_the_off_target_sensor_of_a_zone_no_longer_controlled(monkeypatch):
    """#86: the off target sensor goes with the zone's other room control entities."""
    options = {CONF_ZONES: {"0": {CONF_SENSOR: "sensor.made_up_a", CONF_TARGET: 21.0}, "1": {CONF_TARGET: 22.0}}}
    entities = ROOM_CONTROL_ENTITIES + [
        "at2plus_group_0_room_control_off_target", "at2plus_group_1_room_control_off_target",
    ]

    registry = setup_with_registry(monkeypatch, options, {"e1": entities})

    assert sorted(registry.removed) == [
        "x.at2plus_group_1_room_control_damper", "x.at2plus_group_1_room_control_off_target",
        "x.at2plus_group_1_room_control_target",
    ]


def test_setup_leaves_another_config_entrys_entities_alone(monkeypatch):
    registry = setup_with_registry(
        monkeypatch, {}, {"e1": [], "other": ["at2plus_group_1_room_control_damper"]}
    )

    assert registry.removed == []


def test_setup_removes_all_zones_room_control_entities_when_no_zone_is_controlled(monkeypatch):
    registry = setup_with_registry(monkeypatch, {}, {"e1": ROOM_CONTROL_ENTITIES})

    assert sorted(registry.removed) == [
        "x.at2plus_group_0_room_control_damper", "x.at2plus_group_0_room_control_target",
        "x.at2plus_group_1_room_control_damper", "x.at2plus_group_1_room_control_target",
    ]


def test_a_registry_failure_does_not_stop_setup(monkeypatch):
    registry = FakeRegistry({"e1": ["at2plus_group_1_room_control_damper"]})

    def boom(entity_id):
        raise RuntimeError("registry trouble")

    registry.async_remove = boom

    setup_with_registry(monkeypatch, {}, registry=registry)  # asserts setup returned True


# AC3


def saved_options():
    return {CONF_ZONES: {"0": {CONF_TARGET: 21.0}, "1": {CONF_TARGET: 23.0}, "2": {CONF_TARGET: 25.0}}}


def stored_targets(flow, zones_input):
    run(flow.async_step_init())
    run(flow.async_step_zones(zones_input))
    options = run(flow.async_step_tuning(tuning_input()))["data"]
    return {zone_id: zone[CONF_TARGET] for zone_id, zone in options[CONF_ZONES].items()}


def test_a_target_changed_while_the_form_is_open_survives_an_unedited_save():
    options = saved_options()
    flow = options_flow(options)
    run(flow.async_step_init())
    options[CONF_ZONES]["1"][CONF_TARGET] = 19.5  # the number or an automation, form still open

    run(flow.async_step_zones({"Lounge target": 21.0, "Study target": 23.0, "Group 2 target": 25.0}))
    saved = run(flow.async_step_tuning(tuning_input()))["data"]

    assert {z: v[CONF_TARGET] for z, v in saved[CONF_ZONES].items()} == {"0": 21.0, "1": 19.5, "2": 25.0}


def test_a_target_edited_in_the_form_wins_over_a_changed_stored_target():
    options = saved_options()
    flow = options_flow(options)
    run(flow.async_step_init())
    options[CONF_ZONES]["1"][CONF_TARGET] = 19.5

    run(flow.async_step_zones({"Lounge target": 21.0, "Study target": 24.0, "Group 2 target": 25.0}))
    saved = run(flow.async_step_tuning(tuning_input()))["data"]

    assert saved[CONF_ZONES]["1"][CONF_TARGET] == 24.0


def test_a_whole_number_submitted_for_a_shown_float_counts_as_unedited():
    options = saved_options()
    flow = options_flow(options)
    run(flow.async_step_init())
    options[CONF_ZONES]["0"][CONF_TARGET] = 18.0

    run(flow.async_step_zones({"Lounge target": 21, "Study target": 23, "Group 2 target": 25}))
    saved = run(flow.async_step_tuning(tuning_input()))["data"]

    assert saved[CONF_ZONES]["0"][CONF_TARGET] == 18.0  # int 21 equals the shown 21.0


# Issue #59: the change can also land after the zones page, before the tuning page is saved.


def test_a_target_changed_while_the_tuning_page_is_open_survives_an_unedited_save():
    options = saved_options()
    flow = options_flow(options)
    run(flow.async_step_init())
    run(flow.async_step_zones({"Lounge target": 21.0, "Study target": 23.0, "Group 2 target": 25.0}))
    options[CONF_ZONES]["1"][CONF_TARGET] = 19.5  # the number or a schedule, tuning page open

    saved = run(flow.async_step_tuning(tuning_input()))["data"]

    assert {z: v[CONF_TARGET] for z, v in saved[CONF_ZONES].items()} == {"0": 21.0, "1": 19.5, "2": 25.0}


def test_an_edited_target_is_saved_as_typed_even_if_the_stored_one_changed_later():
    options = saved_options()
    flow = options_flow(options)
    run(flow.async_step_init())
    run(flow.async_step_zones({"Lounge target": 21.0, "Study target": 24.0, "Group 2 target": 25.0}))
    options[CONF_ZONES]["1"][CONF_TARGET] = 19.5

    saved = run(flow.async_step_tuning(tuning_input()))["data"]

    assert saved[CONF_ZONES]["1"][CONF_TARGET] == 24.0


def test_a_zone_left_unedited_on_one_pass_is_saved_as_typed_when_edited_on_the_next():
    options = saved_options()
    flow = options_flow(options)
    run(flow.async_step_init())
    run(flow.async_step_zones({"Lounge target": 21.0, "Study target": 23.0, "Group 2 target": 25.0}))
    run(flow.async_step_zones(None))  # back to the zones page on the same flow
    run(flow.async_step_zones({"Lounge target": 21.0, "Study target": 24.0, "Group 2 target": 25.0}))
    options[CONF_ZONES]["1"][CONF_TARGET] = 19.5

    saved = run(flow.async_step_tuning(tuning_input()))["data"]

    assert saved[CONF_ZONES]["1"][CONF_TARGET] == 24.0


def test_a_zone_never_saved_keeps_working_with_the_default_target():
    flow = options_flow({})
    assert set(stored_targets(flow, {"Lounge target": 22.0, "Study target": 23.5, "Group 2 target": 22.0})) == {
        "0", "1", "2",
    }
