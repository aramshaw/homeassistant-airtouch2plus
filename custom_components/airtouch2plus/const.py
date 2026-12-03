"""Constants for the airtouch2plus integration."""
from __future__ import annotations

from collections import Counter
from typing import Any

# Options keys for room control (#22). They live beside their parser in
# room_control.py, which must not import this package.
from .room_control import CONF_MANUAL_HOLD, CONF_SENSOR, CONF_TARGET, CONF_ZONES

__all__ = [
    "CONF_MANUAL_HOLD",
    "CONF_SENSOR",
    "CONF_TARGET",
    "CONF_ZONES",
    "DOMAIN",
    "zone_labels",
    "zone_name",
]

DOMAIN = "airtouch2plus"


def zone_name(group: Any) -> str:
    """Display name for a zone, falling back to its id before names arrive."""
    return group.name if group.name is not None else f"Group {group.status.id}"


def zone_labels(groups_by_id: dict[int, Any]) -> dict[int, str]:
    """Each zone's name as its entities show it. Two zones with the same name
    get their ids added, so neither one overwrites the other."""
    names = {
        zone_id: group.name if group.name is not None else f"Group {zone_id}"
        for zone_id, group in sorted(groups_by_id.items())
    }
    counts = Counter(names.values())
    return {zone_id: name if counts[name] == 1 else f"{name} ({zone_id})" for zone_id, name in names.items()}
