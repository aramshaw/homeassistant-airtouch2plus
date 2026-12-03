"""Number platform for the AirTouch 2+ integration (zone damper sliders, and
room control's zone targets)."""
from __future__ import annotations

from airtouch2.at2plus import At2PlusClient, At2PlusGroup

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import CONF_TARGET, CONF_ZONES, DOMAIN, zone_name
from .room_control_runner import RoomControlRunner


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Add a damper slider for every zone, and a target for every zone with
    a room sensor. A sensor change in the options reloads the entry, so the
    controlled zones are fixed here."""
    client: At2PlusClient = hass.data[DOMAIN][config_entry.entry_id]
    runner: RoomControlRunner = config_entry.runtime_data
    async_add_entities([
        *(AirTouch2PlusZoneDamper(group) for group in client.groups_by_id.values()),
        *(
            RoomControlTarget(config_entry, client.groups_by_id[zone_id])
            for zone_id in runner.settings.controlled_zones
            if zone_id in client.groups_by_id
        ),
    ])


class AirTouch2PlusZoneDamper(NumberEntity):
    """A zone's damper setting, 0-100% in the console's 5% steps (#11).

    Shows the setting even while the zone is off, as the controller keeps it
    and uses it when the zone turns back on.
    """

    _attr_should_poll = False
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_native_min_value = 0
    _attr_native_max_value = 100
    _attr_native_step = 5
    _attr_mode = NumberMode.SLIDER
    _attr_icon = "mdi:valve"

    def __init__(self, group: At2PlusGroup) -> None:
        self._group = group
        self._ac_id = next(iter(group._client.aircons_by_id))
        self._attr_unique_id = f"at2plus_group_{group.status.id}_damper"

    @property
    def name(self) -> str:
        return f"{zone_name(self._group)} Damper"

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(identifiers={(DOMAIN, f"at2plus_ac_{self._ac_id}")})

    @property
    def native_value(self) -> int:
        return self._group.status.damp

    @property
    def available(self) -> bool:
        return self._group._client.connected

    async def async_set_native_value(self, value: float) -> None:
        await self._group.set_damp(int(value))

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._group.add_callback(self.async_write_ha_state))
        self.async_on_remove(
            self._group._client.add_connection_callback(self.async_write_ha_state)
        )


class RoomControlTarget(NumberEntity):
    """A controlled zone's room control target (#54).

    Stored in the entry's options, where the options screen keeps it, so the
    two always agree. Setting it updates the options; the update listener
    hands the new target to the running room control without a reload.
    """

    _attr_should_poll = False
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    # The options screen's target range (config_flow.TARGET_SELECTOR).
    _attr_native_min_value = 16
    _attr_native_max_value = 30
    _attr_native_step = 0.5
    _attr_mode = NumberMode.BOX
    _attr_icon = "mdi:thermometer"

    def __init__(self, entry: ConfigEntry, group: At2PlusGroup) -> None:
        self._entry = entry
        self._runner: RoomControlRunner = entry.runtime_data
        self._group = group
        self._zone_id = group.status.id
        self._attr_unique_id = f"at2plus_group_{self._zone_id}_room_control_target"

    @property
    def name(self) -> str:
        return f"{zone_name(self._group)} target temperature"

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(identifiers={(DOMAIN, f"at2plus_ac_{self._runner.ac_id}")})

    @property
    def native_value(self) -> float | None:
        zone = self._runner.settings.zones.get(self._zone_id)
        return None if zone is None else zone.target

    async def async_set_native_value(self, value: float) -> None:
        # New dicts, not edits in place: HA only calls the update listener
        # when the options compare different.
        options = self._entry.options
        key = str(self._zone_id)
        zones = dict(options.get(CONF_ZONES, {}))
        zones[key] = {**zones.get(key, {}), CONF_TARGET: value}
        self.hass.config_entries.async_update_entry(self._entry, options={**options, CONF_ZONES: zones})

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._runner.add_listener(self.async_write_ha_state))
