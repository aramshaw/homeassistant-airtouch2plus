# Issue #14: climate entity on HA's native_ temperature API, tenths of a degree.
# AC1 "native_ properties, Celsius, old names gone" -> unit (stubbed entity) + static AST check
# AC2 "23.7 shows as 23.7" -> unit (entity) + library decode test in test_ac_status.py
# AC3 "target steps in whole degrees" -> unit (entity attribute)
# AC4 "hacs.json declares HA 2026.11.0" -> unit (read the file)
# AC5 "unique IDs unchanged" -> unit (entity)
# AC6 "real system shows tenths, no deprecation warning" -> MANUAL
import ast
import json
import os
from types import SimpleNamespace

from custom_components.airtouch2plus.Airtouch2PlusClimateEntity import (
    Airtouch2PlusClimateEntity,
)

ROOT = os.path.join(os.path.dirname(__file__), "..")
ENTITY_FILE = os.path.join(
    ROOT, "custom_components", "airtouch2plus", "Airtouch2PlusClimateEntity.py"
)
DEPRECATED_NAMES = {"current_temperature", "target_temperature", "_attr_temperature_unit"}


def make_entity(temperature=23.7, set_point=24.0, ac_id=0):
    status = SimpleNamespace(id=ac_id, temperature=temperature, set_point=set_point)
    ac = SimpleNamespace(status=status, ability=None)
    return Airtouch2PlusClimateEntity(ac)


def test_current_temperature_keeps_tenths():
    entity = make_entity(temperature=23.7)
    assert entity.native_current_temperature == 23.7
    assert entity.precision == 0.1


def test_target_temperature_reads_the_set_point():
    assert make_entity(set_point=21.0).native_target_temperature == 21.0


def test_unit_is_celsius_and_target_steps_in_whole_degrees():
    entity = make_entity()
    assert entity.native_temperature_unit == "°C"
    assert entity.target_temperature_step == 1.0


def test_unique_id_is_unchanged():
    assert make_entity(ac_id=0).unique_id == "at2plus_ac_0"


def test_deprecated_temperature_names_are_gone():
    with open(ENTITY_FILE, encoding="utf-8") as f:
        tree = ast.parse(f.read())
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef):
            found.add(node.name)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            found.add(node.target.id)
        elif isinstance(node, ast.Assign):
            found.update(t.id for t in node.targets if isinstance(t, ast.Name))
    assert not DEPRECATED_NAMES & found, sorted(DEPRECATED_NAMES & found)


def test_hacs_requires_home_assistant_with_the_native_api():
    with open(os.path.join(ROOT, "hacs.json"), encoding="utf-8") as f:
        assert json.load(f)["homeassistant"] == "2026.11.0"
