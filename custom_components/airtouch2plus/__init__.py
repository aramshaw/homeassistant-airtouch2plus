"""The airtouch2 integration."""
from __future__ import annotations

# Use the airtouch2 library bundled in this integration (no pip/git needed at
# install time). This must run before importing airtouch2.
import asyncio
import logging
import os
import re
import sys

sys.path.insert(0, os.path.dirname(__file__))

from airtouch2.at2plus import At2PlusClient

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .const import DOMAIN
from .room_control import Settings, config_from_options, only_targets_changed
from .room_control_runner import RoomControlRunner
from .zone_migration import migrate_zone_devices

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR, Platform.CLIMATE, Platform.FAN, Platform.NUMBER, Platform.SELECT,
    Platform.SENSOR, Platform.SWITCH,
]

# How long setup waits for each aircon's capabilities (model name, modes, fan
# speeds) before loading the platforms without them (#15).
ABILITY_WAIT_SECONDS = 10

# The per-zone room control entities: the suggested damper, the target and
# the off target sensor (#86).
_ROOM_CONTROL_ZONE_ENTITY = re.compile(
    r"^at2plus_group_(\d+)_room_control_(?:damper|target|off_target)$")


async def _wait_for_abilities(client: At2PlusClient) -> None:
    """Let entities load with their names and modes. Carry on without them
    after the timeout: they are applied whenever they arrive."""
    try:
        await asyncio.wait_for(
            asyncio.gather(*(ac.wait_until_ready() for ac in client.aircons_by_id.values())),
            ABILITY_WAIT_SECONDS,
        )
    except TimeoutError:
        _LOGGER.warning(
            "AirTouch aircon capabilities not received within %s s; continuing without them",
            ABILITY_WAIT_SECONDS,
        )


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up airtouch2 from a config entry."""

    hass.data.setdefault(DOMAIN, {})
    client = At2PlusClient(entry.data[CONF_HOST])
    try:
        if not await client.connect():
            raise ConfigEntryNotReady(
                f"Airtouch2+ client failed to connect to {entry.data[CONF_HOST]}")
        client.run()
        await client.wait_for_ac()
        if not client.aircons_by_id:
            raise ConfigEntryNotReady("No AC units were found")
        await _wait_for_abilities(client)
        hass.data[DOMAIN][entry.entry_id] = client
        # Room control (#23). It sets zone dampers only while its switch is on (#24).
        entry.runtime_data = RoomControlRunner(hass, client, config_from_options(entry.options))
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
        # Saved options take effect without a restart (#22, #54).
        entry.async_on_unload(entry.add_update_listener(_async_options_updated))
        # Zones now sit on the aircon device: keep their rooms, drop the old
        # per-zone devices (#11). Runs after the platforms have registered them.
        # Housekeeping only, so a failure is logged, not fatal.
        try:
            migrate_zone_devices(
                dr.async_get(hass), er.async_get(hass), er.async_entries_for_device,
                client.groups_by_id,
            )
        except Exception:
            _LOGGER.exception("Could not move AirTouch zones onto the aircon device")
        # Zones whose room sensor was cleared no longer get room control
        # entities; drop the ones left behind (#56). Housekeeping only.
        try:
            _remove_uncontrolled_room_control_entities(hass, entry, entry.runtime_data.settings)
        except Exception:
            _LOGGER.exception("Could not remove room control entities of uncontrolled zones")
        # Last, so a failed setup leaves no room control timer or listener.
        entry.runtime_data.start()
    except BaseException:
        # Incomplete setup (including a timeout) must not leave TCP tasks or
        # sockets behind when Home Assistant retries the config entry.
        # (From slippery-carrot's AirTouch 2+ Enhanced v0.5.2.)
        hass.data[DOMAIN].pop(entry.entry_id, None)
        await client.stop()
        raise

    return True


def _remove_uncontrolled_room_control_entities(
    hass: HomeAssistant, entry: ConfigEntry, settings: Settings
) -> None:
    """Remove this entry's per-zone room control entities for zones
    that have no room sensor (#56). Mapping a sensor again brings them back
    with the same unique IDs. Nothing else is touched."""
    registry = er.async_get(hass)
    for registered in er.async_entries_for_config_entry(registry, entry.entry_id):
        match = _ROOM_CONTROL_ZONE_ENTITY.match(registered.unique_id or "")
        if match and int(match.group(1)) not in settings.controlled_zones:
            registry.async_remove(registered.entity_id)


async def _async_options_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Apply saved options without restarting Home Assistant.

    A change to zone targets alone goes to the running room control, so a
    target number or schedule doesn't drop the connection (#54). Anything
    else, including an entry change that leaves the options as they were,
    reloads the entry (#22).
    """
    runner: RoomControlRunner = entry.runtime_data
    settings = config_from_options(entry.options)
    if only_targets_changed(runner.settings, settings):
        runner.update_settings(settings)
        return
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    if unload_ok := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        entry.runtime_data.stop()
        client: At2PlusClient = hass.data[DOMAIN].pop(entry.entry_id)
        await client.stop()

    return unload_ok
