"""Issue #48: same-named zones keep separate entries in the status attributes.

All zones and names here are made up.

AC1 "two zones with the same name both appear, labelled as the options screen labels them"
    -> unit (const.zone_labels) plus the status sensor's attributes and the options flow's labels
AC2 "zones with distinct names keep their current keys" -> unit
AC3 "gate passes" -> the gate itself
"""
from types import SimpleNamespace

from custom_components.airtouch2plus import config_flow, const, sensor as sensor_platform


def group(zone_id, name):
    return SimpleNamespace(name=name, status=SimpleNamespace(id=zone_id))


def test_distinct_names_are_kept_as_they_are():
    groups = {1: group(1, "Lounge"), 2: group(2, None)}
    assert const.zone_labels(groups) == {1: "Lounge", 2: "Group 2"}


def test_same_names_get_their_ids_added():
    groups = {3: group(3, "Bedroom"), 1: group(1, "Bedroom"), 2: group(2, "Study")}
    assert const.zone_labels(groups) == {1: "Bedroom (1)", 2: "Study", 3: "Bedroom (3)"}


def test_the_options_flow_uses_the_shared_labels():
    groups = {1: group(1, "Bedroom"), 2: group(2, "Bedroom")}
    assert config_flow.zone_labels is const.zone_labels
    assert const.zone_labels(groups) == {1: "Bedroom (1)", 2: "Bedroom (2)"}


def test_the_status_sensor_lists_both_same_named_zones():
    advice = SimpleNamespace(
        status="ok", reason=SimpleNamespace(value="adjusted"), change=None, suggested=50, current=50
    )
    other = SimpleNamespace(
        status="ok", reason=SimpleNamespace(value="adjusted"), change=None, suggested=60, current=50
    )
    runner = SimpleNamespace(
        ac_id=0,
        client=SimpleNamespace(groups_by_id={1: group(1, "Bedroom"), 2: group(2, "Bedroom"), 3: group(3, "Study")}),
        reason=None,
        zones={1: advice, 2: other, 3: advice},
    )
    zones = sensor_platform.RoomControlStatus(runner).extra_state_attributes["zones"]
    assert list(zones) == ["Bedroom (1)", "Bedroom (2)", "Study"]
    assert zones["Bedroom (1)"]["suggested_damper"] == 50
    assert zones["Bedroom (2)"]["suggested_damper"] == 60
