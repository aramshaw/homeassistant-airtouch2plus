"""Constants for the airtouch2plus integration."""

# Options keys for room control (#22). They live beside their parser in
# room_control.py, which must not import this package.
from .room_control import CONF_MANUAL_HOLD, CONF_SENSOR, CONF_TARGET, CONF_ZONES

__all__ = [
    "CONF_MANUAL_HOLD", "CONF_SENSOR", "CONF_TARGET", "CONF_ZONES", "DOMAIN", "zone_name",
]

DOMAIN = "airtouch2plus"


def zone_name(group) -> str:
    """A zone's name as every entity and the options screen show it: the name
    the controller reported, or "Group <id>" until it does. The library's
    At2PlusGroup.__str__ keeps its own copy, as it can't import this package."""
    return group.name if group.name is not None else f"Group {group.status.id}"
