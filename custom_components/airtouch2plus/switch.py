"""Switch platform for the AirTouch 2+ integration (room control on/off, #23)."""
from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import ExtraStoredData, RestoredExtraData, RestoreEntity

from .const import DOMAIN
from .room_control_runner import RoomControlRunner


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Add the Room control switch."""
    async_add_entities([RoomControlSwitch(config_entry.runtime_data)])


class RoomControlSwitch(SwitchEntity, RestoreEntity):
    """Turns room control on or off. Off on a fresh install; keeps its state
    across restarts. On, room control sets the zone dampers (#24) and the
    set-point (#25). Restoring to on sends nothing until a fresh status has
    arrived.

    The baseline, the aircon's set-point and any set-point room control sent
    and hadn't seen echoed are saved with the switch's state, so after a
    restart the baseline is the user's set-point, not one room control had
    moved to. So is a baseline still waiting to go back after switching off:
    it still goes back after a restart. So are the own dampers of zones the
    airflow floor holds open (#93), through a restart or a reload."""

    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_name = "Room control"
    _attr_icon = "mdi:home-thermometer"

    def __init__(self, runner: RoomControlRunner) -> None:
        self._runner = runner
        self._attr_unique_id = f"at2plus_ac_{runner.ac_id}_room_control"

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(identifiers={(DOMAIN, f"at2plus_ac_{self._runner.ac_id}")})

    @property
    def is_on(self) -> bool:
        return self._runner.enabled

    async def async_turn_on(self, **kwargs: Any) -> None:
        self._runner.set_enabled(True)
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        self._runner.set_enabled(False)
        self.async_write_ha_state()

    @property
    def extra_restore_state_data(self) -> ExtraStoredData:
        return RestoredExtraData({
            "baseline": self._runner.baseline,
            "setpoint": self._runner.last_setpoint,
            "sent": self._runner.sent_setpoint,
            "restore": self._runner.pending_restore,
            "spill": self._runner.spill_dampers,
        })

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        enabled = last is not None and last.state == STATE_ON
        if last is not None:
            extra = await self.async_get_last_extra_data()
            if extra is not None:
                saved = extra.as_dict()
                self._runner.restore_spill(saved.get("spill"))
                if enabled:
                    self._runner.restore(
                        saved.get("baseline"), saved.get("setpoint"), saved.get("sent"))
                else:
                    self._runner.restore_pending(
                        saved.get("restore"), saved.get("setpoint"), saved.get("sent"))
        self._runner.set_enabled(enabled)
