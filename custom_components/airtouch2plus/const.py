"""Constants for the airtouch2plus integration."""

# Options keys for room control (#22). They live beside their parser in
# room_control.py, which must not import this package.
from .room_control import CONF_MANUAL_HOLD, CONF_SENSOR, CONF_TARGET, CONF_ZONES

__all__ = ["CONF_MANUAL_HOLD", "CONF_SENSOR", "CONF_TARGET", "CONF_ZONES", "DOMAIN"]

DOMAIN = "airtouch2plus"
