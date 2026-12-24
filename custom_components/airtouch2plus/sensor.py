"""Sensor platform for the AirTouch 2+ integration (console temperatures)."""
from __future__ import annotations

import logging
from datetime import timedelta

from airtouch2.at2plus import At2PlusClient

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE, UnitOfTemperature, UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_time_interval

from .const import DOMAIN, zone_labels, zone_name
from .room_control_runner import RoomControlRunner

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up AirTouch 2+ sensors: connection uptime and consoles.

    Console temperatures arrive in the (unsolicited) 0x2B status, which may not
    have been received yet at setup, so sensors are added as consoles appear.
    """
    client: At2PlusClient = hass.data[DOMAIN][config_entry.entry_id]
    async_add_entities([AirTouchConnectionUptime(client)])
    # Room control's advisory sensors (#23). A sensor change in the options
    # reloads the entry, so the controlled zones are fixed here.
    runner: RoomControlRunner = config_entry.runtime_data
    zones = [
        client.groups_by_id[zone_id]
        for zone_id in runner.settings.controlled_zones
        if zone_id in client.groups_by_id
    ]
    async_add_entities([
        RoomControlSuggestedSetpoint(runner),
        RoomControlStatus(runner),
        *(RoomControlSuggestedDamper(runner, group) for group in zones),
        *(RoomControlOffTarget(runner, group) for group in zones),
    ])
    added: set[int] = set()

    @callback
    def discover_consoles() -> None:
        new = [i for i in client.console_temperatures if i not in added]
        if not new:
            return
        added.update(new)
        async_add_entities(
            AirTouch2PlusConsoleTemperature(client, index) for index in new
        )

    discover_consoles()
    config_entry.async_on_unload(
        client.add_console_temperature_callback(discover_consoles)
    )


class AirTouch2PlusConsoleTemperature(SensorEntity):
    """The temperature reported by an AirTouch 2+ wall console."""

    _attr_should_poll = False
    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, client: At2PlusClient, console_index: int) -> None:
        self._client = client
        self._index = console_index
        # Attach to the (first) AC device, matching the climate entity's device id.
        self._ac_id = next(iter(client.aircons_by_id))
        self._attr_unique_id = f"at2plus_console_{console_index}_temperature"
        self._attr_name = f"Console {console_index + 1} Temperature"

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(identifiers={(DOMAIN, f"at2plus_ac_{self._ac_id}")})

    @property
    def native_value(self) -> float | None:
        return self._client.console_temperatures.get(self._index)

    @property
    def available(self) -> bool:
        return self._client.connected and self._index in self._client.console_temperatures

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(
            self._client.add_console_temperature_callback(self.async_write_ha_state)
        )
        self.async_on_remove(
            self._client.add_connection_callback(self.async_write_ha_state)
        )



class AirTouchConnectionUptime(SensorEntity):
    """Seconds elapsed on the currently established TCP session."""

    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_name = "TCP connection uptime"
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.SECONDS
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, client: At2PlusClient) -> None:
        self._client = client
        self._ac_id = next(iter(client.aircons_by_id))
        self._attr_unique_id = f"at2plus_ac_{self._ac_id}_tcp_connection_uptime"

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(identifiers={(DOMAIN, f"at2plus_ac_{self._ac_id}")})

    @property
    def native_value(self) -> int:
        # Zero when offline; a new successful connection starts a new timer.
        return self._client.connection_uptime_seconds

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(
            self._client.add_connection_callback(self.async_write_ha_state)
        )
        # Recalculate the value locally each minute: no controller requests.
        self.async_on_remove(
            async_track_time_interval(
                self.hass, self._refresh_uptime, timedelta(minutes=1)
            )
        )

    @callback
    def _refresh_uptime(self, _now: object) -> None:
        self.async_write_ha_state()


class _RoomControlSensor(SensorEntity):
    """Shows what room control would do (#23). Computed whether the Room
    control switch is on or off, to compare with manual settings."""

    _attr_should_poll = False

    def __init__(self, runner: RoomControlRunner) -> None:
        self._runner = runner

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(identifiers={(DOMAIN, f"at2plus_ac_{self._runner.ac_id}")})

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._runner.add_listener(self.async_write_ha_state))


class RoomControlSuggestedDamper(_RoomControlSensor):
    """The damper room control suggests for a zone, or its current damper
    when it suggests no change."""

    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_icon = "mdi:valve"

    def __init__(self, runner: RoomControlRunner, group) -> None:
        super().__init__(runner)
        self._group = group
        self._zone_id = group.status.id
        self._attr_unique_id = f"at2plus_group_{self._zone_id}_room_control_damper"

    @property
    def name(self) -> str:
        return f"{zone_name(self._group)} suggested damper"

    @property
    def available(self) -> bool:
        return self._zone_id in self._runner.zones

    @property
    def native_value(self) -> int | None:
        advice = self._runner.zones.get(self._zone_id)
        return None if advice is None else advice.suggested

    @property
    def extra_state_attributes(self) -> dict | None:
        advice = self._runner.zones.get(self._zone_id)
        return None if advice is None else _zone_attributes(advice)


class RoomControlOffTarget(_RoomControlSensor):
    """How far a zone's room is from its target (#86): room temperature
    minus target, in °C. Positive is warmer than the target, in any mode.
    No temperature device class: Home Assistant would convert a difference
    as if it were a temperature (1 °C would show as 33.8 °F)."""

    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:thermometer-lines"

    def __init__(self, runner: RoomControlRunner, group) -> None:
        super().__init__(runner)
        self._group = group
        self._zone_id = group.status.id
        self._attr_unique_id = f"at2plus_group_{self._zone_id}_room_control_off_target"

    @property
    def name(self) -> str:
        return f"{zone_name(self._group)} off target"

    @property
    def available(self) -> bool:
        return self._zone_id in self._runner.off_target

    @property
    def native_value(self) -> float | None:
        return self._runner.off_target.get(self._zone_id)


class RoomControlSuggestedSetpoint(_RoomControlSensor):
    """The set-point room control suggests, or the current one when it
    suggests no change. While room control is active, it is the set-point
    being sent, until the aircon echoes it (#25)."""

    _attr_has_entity_name = True
    _attr_name = "Suggested set-point"
    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS

    def __init__(self, runner: RoomControlRunner) -> None:
        super().__init__(runner)
        self._attr_unique_id = f"at2plus_ac_{runner.ac_id}_room_control_setpoint"

    @property
    def available(self) -> bool:
        return self._runner.setpoint is not None

    @property
    def native_value(self) -> int | None:
        advice = self._runner.setpoint
        return None if advice is None else advice.suggested

    @property
    def extra_state_attributes(self) -> dict | None:
        advice = self._runner.setpoint
        if advice is None:
            return None
        return {
            "reason": advice.reason.value,
            "change_suggested": advice.change,
            "average_target": self._runner.average,
        }


class RoomControlStatus(_RoomControlSensor):
    """off, active or paused, with the reason when paused and each zone's
    advice in the attributes. A zone's own status is advisory while the
    switch is off, and with it on while waiting for a fresh status after
    start-up, a reload or a reconnect."""

    _attr_has_entity_name = True
    _attr_name = "Room control status"
    _attr_icon = "mdi:home-thermometer-outline"

    def __init__(self, runner: RoomControlRunner) -> None:
        super().__init__(runner)
        self._attr_unique_id = f"at2plus_ac_{runner.ac_id}_room_control_status"

    @property
    def native_value(self) -> str:
        return self._runner.status

    @property
    def extra_state_attributes(self) -> dict:
        labels = zone_labels(self._runner.client.groups_by_id)
        return {
            "reason": None if self._runner.reason is None else self._runner.reason.value,
            "zones": {
                labels[zone_id]: _zone_attributes(advice)
                for zone_id, advice in self._runner.zones.items()
            },
        }


def _zone_attributes(advice) -> dict:
    return {
        "status": advice.status,
        "reason": advice.reason.value,
        "change_suggested": advice.change,
        "suggested_damper": advice.suggested,
        "current_damper": advice.current,
    }
