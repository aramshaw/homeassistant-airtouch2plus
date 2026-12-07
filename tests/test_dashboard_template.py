# Issue #87: the template dashboard, docs/dashboard.yaml.
# AC1 "layout, built-in cards only, every placeholder listed at the top" -> unit (parse the file)
# AC2 "pasting it gives a working dashboard" -> MANUAL (no Home Assistant here); card and feature
#     options cross-checked against the Home Assistant dashboard docs
# AC3 "guide has a Dashboard section, README links to it" -> unit (read the docs)
# AC4 "screenshot shows no household data" -> no test (no screenshot in this change)
# AC5 "the YAML parses and its entity names match what the integration creates" -> unit
#     (entity IDs worked out from the entity classes, so a rename fails here)
# AC6 "CHANGELOG entry under Added" -> no test (copy)
import os
import re
from types import SimpleNamespace

import yaml
from airtouch2.at2plus.At2PlusGroup import At2PlusGroup
from airtouch2.protocol.at2plus.enums import GroupPower
from airtouch2.protocol.at2plus.messages.GroupStatus import GroupStatus

from custom_components.airtouch2plus import number as number_platform
from custom_components.airtouch2plus import select as select_platform
from custom_components.airtouch2plus import sensor as sensor_platform
from custom_components.airtouch2plus import switch as switch_platform
from custom_components.airtouch2plus.Airtouch2PlusClimateEntity import Airtouch2PlusClimateEntity
from custom_components.airtouch2plus.Airtouch2PlusGroupEntity import AirTouch2PlusGroupEntity
from custom_components.airtouch2plus.binary_sensor import AirTouchConnectionSensor

ROOT = os.path.join(os.path.dirname(__file__), "..")
TEMPLATE = os.path.join(ROOT, "docs", "dashboard.yaml")
GUIDE = os.path.join(ROOT, "docs", "room-control.md")
README = os.path.join(ROOT, "README.md")

# The template's placeholders: an aircon the controller calls "Aircon" and
# zones called "Zone 1" to "Zone 3". Zones 1 and 2 have room sensors.
AIRCON_NAME = "Aircon"
ZONES = {0: "Zone 1", 1: "Zone 2", 2: "Zone 3"}
# Entities the user brings: room sensors and an optional outside sensor.
USER_ENTITIES = {
    "sensor.zone_1_room_temperature",
    "sensor.zone_2_room_temperature",
    "sensor.outside_temperature",
}
BUILT_IN_CARDS = {"heading", "tile", "markdown", "history-graph"}
ENTITY_ID = re.compile(r"\b(?:binary_sensor|climate|fan|number|select|sensor|switch)\.[a-z0-9_]+")


def slugify(text: str) -> str:
    """Home Assistant's slugify, for the plain names used here: lower case,
    and each run of anything else becomes one underscore."""
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


def entity_id(domain: str, entity, device_name: str) -> str:
    """The entity ID Home Assistant generates when it first registers an
    entity on a device with no area. Since Home Assistant 2026.4 (core PR
    #162763, entity_registry._async_get_full_entity_name) the device name
    goes in front of every entity's name, with or without has_entity_name.
    Without has_entity_name, a name that already starts with the device name
    has it stripped first, so the climate entity "AC Aircon" stays
    climate.ac_aircon. Installs from before 2026.4 keep their older IDs."""
    name = entity.name
    if not getattr(entity, "has_entity_name", False):
        if slugify(name) == slugify(device_name):
            name = ""
        elif name.lower().startswith(f"{device_name.lower()} "):
            name = name[len(device_name) + 1:]
    return f"{domain}.{slugify(f'{device_name} {name}')}"


def make_world():
    """The integration's entities, built from their classes, and fakes for
    what they read."""
    client = SimpleNamespace(
        aircons_by_id={0: None}, groups_by_id={}, connected=True,
        favourites=[], active_favourite_id=None,
    )
    for zone_id, name in ZONES.items():
        group = At2PlusGroup(GroupStatus(zone_id, GroupPower.ON, 50, False, False), client)
        group.name = name
        client.groups_by_id[zone_id] = group
    advice = SimpleNamespace(status="active", reason=SimpleNamespace(value="adjusted"),
                             change=True, suggested=50, current=40)
    runner = SimpleNamespace(
        ac_id=0, client=client, status="active", reason=None,
        zones={zone_id: advice for zone_id in ZONES},
        setpoint=SimpleNamespace(reason=SimpleNamespace(value="holding"), change=False, suggested=22),
        baseline=22,
    )
    entry = SimpleNamespace(runtime_data=runner, options={})
    climate = Airtouch2PlusClimateEntity(
        SimpleNamespace(status=SimpleNamespace(id=0), ability=SimpleNamespace(name=AIRCON_NAME)))
    return client, runner, entry, climate


def integration_entities() -> dict[str, object]:
    """Every entity the integration creates for the placeholder aircon and
    zones, by the entity ID Home Assistant would give it."""
    client, runner, entry, climate = make_world()
    device = climate.device_info["name"]
    entities = [
        ("climate", climate),
        ("binary_sensor", AirTouchConnectionSensor(client)),
        ("switch", switch_platform.RoomControlSwitch(runner)),
        ("sensor", sensor_platform.RoomControlStatus(runner)),
        ("sensor", sensor_platform.RoomControlSuggestedSetpoint(runner)),
        ("select", select_platform.AirTouch2PlusFavouriteSelect(client)),
    ]
    for group in client.groups_by_id.values():
        entities += [
            ("fan", AirTouch2PlusGroupEntity(group)),
            ("number", number_platform.RoomControlTarget(entry, group)),
            ("sensor", sensor_platform.RoomControlSuggestedDamper(runner, group)),
            ("sensor", sensor_platform.RoomControlOffTarget(runner, group)),
        ]
    return {entity_id(domain, entity, device): entity for domain, entity in entities}


def read(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


def load_template() -> dict:
    return yaml.safe_load(read(TEMPLATE))


def cards(template: dict) -> list[dict]:
    [view] = template["views"]
    return [card for section in view["sections"] for card in section["cards"]]


def referenced_entities(text: str) -> set[str]:
    return set(ENTITY_ID.findall(text))


def body(text: str) -> str:
    """The template without its comment lines."""
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


def header(text: str) -> str:
    """The comment block at the top of the template."""
    lines = []
    for line in text.splitlines():
        if line and not line.startswith("#"):
            break
        lines.append(line)
    return "\n".join(lines)


def test_template_is_one_sections_view():
    [view] = load_template()["views"]
    assert view["type"] == "sections"
    assert view["sections"]


def test_template_uses_built_in_cards_only():
    types = {card["type"] for card in cards(load_template())}
    assert types <= BUILT_IN_CARDS, sorted(types - BUILT_IN_CARDS)


def test_every_entity_is_one_the_integration_creates_or_a_listed_user_sensor():
    unknown = referenced_entities(read(TEMPLATE)) - set(integration_entities()) - USER_ENTITIES
    assert not unknown, sorted(unknown)


def test_template_shows_each_entity_the_layout_needs():
    ids = integration_entities()
    by_name = {entity.name: eid for eid, entity in ids.items()}
    climate = next(eid for eid in ids if eid.startswith("climate."))
    needed = {
        climate,
        by_name["TCP connection"], by_name["Room control"], by_name["Room control status"],
        by_name["Suggested set-point"], by_name["Favourite"],
        # Every zone has a fan tile: zones 1 and 2 under Rooms, zone 3 under Other zones.
        by_name["Zone 1"], by_name["Zone 2"], by_name["Zone 3"],
        # Zones with a room sensor have room control's entities.
        by_name["Zone 1 target temperature"], by_name["Zone 2 target temperature"],
        by_name["Zone 1 suggested damper"], by_name["Zone 2 suggested damper"],
        by_name["Zone 1 off target"], by_name["Zone 2 off target"],
        "sensor.zone_1_room_temperature", "sensor.zone_2_room_temperature",
    }
    missing = needed - referenced_entities(body(read(TEMPLATE)))
    assert not missing, sorted(missing)


def test_every_placeholder_is_listed_at_the_top():
    text = read(TEMPLATE)
    used = referenced_entities(body(text))
    top = header(text)
    placeholders = {slugify(f"AC {AIRCON_NAME}")} | {slugify(name) for name in ZONES.values()}
    placeholders |= used & USER_ENTITIES
    missing = {p for p in placeholders if p not in top}
    assert not missing, sorted(missing)


def test_attributes_the_template_reads_are_ones_the_entities_have():
    ids = integration_entities()
    attributes = {
        eid: set(entity.extra_state_attributes or {})
        for eid, entity in ids.items() if hasattr(type(entity), "extra_state_attributes")
    }
    # The keys of each zone in the status sensor's zones attribute, which the
    # markdown card's zone table reads.
    status = next(entity for entity in ids.values() if entity.name == "Room control status")
    zone_keys = {key for zone in status.extra_state_attributes["zones"].values() for key in zone}
    wanted = []
    for card in cards(load_template()):
        for item in [card, *card.get("badges", [])]:
            content = item.get("state_content", [])
            for attribute in [content] if isinstance(content, str) else content:
                if attribute != "state":
                    wanted.append((item["entity"], attribute))
        if card["type"] == "markdown":
            content = card["content"]
            wanted += re.findall(r"state_attr\('([^']+)',\s*'(\w+)'\)", content)
            keys = set(re.findall(r"\binfo\.(\w+)", content))
            assert keys and keys <= zone_keys, sorted(keys - zone_keys)
    assert wanted
    for eid, attribute in wanted:
        assert attribute in attributes.get(eid, set()), (eid, attribute)


def test_guide_has_a_dashboard_section_and_the_readme_links_to_it():
    guide = read(GUIDE)
    assert re.search(r"^## Dashboard$", guide, re.MULTILINE)
    assert "(dashboard.yaml)" in guide
    assert "docs/room-control.md#dashboard" in read(README)
