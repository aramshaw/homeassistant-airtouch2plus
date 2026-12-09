"""Constants for the airtouch2plus integration."""
from collections import Counter

# Options keys for room control (#22). They live beside their parser in
# room_control.py, which must not import this package.
from .room_control import CONF_MANUAL_HOLD, CONF_SENSOR, CONF_SPILL_ZONE, CONF_TARGET, CONF_ZONES

__all__ = [
    "CONF_MANUAL_HOLD", "CONF_SENSOR", "CONF_SPILL_ZONE", "CONF_TARGET", "CONF_ZONES", "DOMAIN", "zone_labels",
    "zone_name",
]

DOMAIN = "airtouch2plus"


def zone_name(group) -> str:
    """A zone's name as every entity and the options screen show it: the name
    the controller reported, or "Group <id>" until it does. The library's
    At2PlusGroup.__str__ keeps its own copy, as it can't import this package."""
    return group.name if group.name is not None else f"Group {group.status.id}"


def zone_labels(groups_by_id: dict) -> dict[int, str]:
    """Each zone's name as its entities show it. Two zones with the same name
    get their ids added, so neither one overwrites the other in the options
    screen or the status sensor's attributes."""
    names = {zone_id: zone_name(group) for zone_id, group in sorted(groups_by_id.items())}
    counts = Counter(names.values())
    return {zone_id: name if counts[name] == 1 else f"{name} ({zone_id})" for zone_id, name in names.items()}
