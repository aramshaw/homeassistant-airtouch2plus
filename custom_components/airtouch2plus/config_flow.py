"""Config flow for airtouch2 integration."""
from __future__ import annotations

import logging
from typing import Any

from airtouch2.at2plus import At2PlusClient
import voluptuous as vol

from homeassistant import config_entries
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResult
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.selector import (
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .const import CONF_MANUAL_HOLD, CONF_SENSOR, CONF_SPILL_ZONE, CONF_TARGET, CONF_ZONES, DOMAIN, zone_labels
from .room_control import SPILL_NONE, Settings, ZoneSettings, config_from_options

_LOGGER = logging.getLogger(__name__)

STEP_USER_DATA_SCHEMA = vol.Schema({vol.Required(CONF_HOST): str})

# Options screen (#22): (min, max, step) per tuning value, in the units of
# room_control.Config. Labels and units are in strings.json.
TUNING_RANGES: dict[str, tuple[float, float, float | str]] = {
    "kp_cool": (0, 100, "any"),
    "ki_cool": (0, 1, "any"),
    "kp_heat": (0, 100, "any"),
    "ki_heat": (0, 1, "any"),
    "deadband": (0, 3, 0.1),
    "min_interval": (0, 3600, 1),
    "step": (5, 25, 5),  # multiples of the controller's 5% (#71)
    "zone_min": (0, 100, 5),
    "airflow_floor": (0, 1000, 5),
    "stale_after": (60, 86400, 1),
    "short_threshold": (0.1, 5, 0.1),
    "short_time": (0, 7200, 1),
    "satisfied_time": (0, 7200, 1),
    "setpoint_step": (1, 5, 1),
    "max_offset": (0, 10, 1),
    CONF_MANUAL_HOLD: (0, 1440, 1),
}
TARGET_SELECTOR = NumberSelector(
    NumberSelectorConfig(min=16, max=30, step=0.5, unit_of_measurement="°C", mode=NumberSelectorMode.BOX)
)
SENSOR_SELECTOR = EntitySelector(EntitySelectorConfig(domain="sensor", device_class="temperature"))

async def validate_input(hass: HomeAssistant, data: dict[str, Any]) -> dict[str, Any]:
    """Validate the user input allows us to connect."""
    client = At2PlusClient(data[CONF_HOST])

    try:
        if not await client.connect():
            raise CannotConnect

        client.run()
        await client.wait_for_ac()
        if not client.aircons_by_id:
            raise NoUnits
    finally:
        # Discovery is temporary; never leak a client after a failed setup.
        await client.stop()
    # Return info that you want to store in the config entry.
    return {"title": "Airtouch 2+ Control System"}


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for airtouch2plus."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Handle the initial step."""
        if user_input is None:
            return self.async_show_form(
                step_id="user", data_schema=STEP_USER_DATA_SCHEMA
            )

        errors = {}

        try:
            info = await validate_input(self.hass, user_input)
        except CannotConnect:
            errors["base"] = "cannot_connect"
        except NoUnits:
            errors["base"] = "no_units"
        except Exception:  # pylint: disable=broad-except
            _LOGGER.exception("Unexpected exception")
            errors["base"] = "unknown"
        else:
            return self.async_create_entry(title=info["title"], data=user_input)

        return self.async_show_form(
            step_id="user", data_schema=STEP_USER_DATA_SCHEMA, errors=errors
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: config_entries.ConfigEntry) -> RoomControlOptionsFlow:
        """The Configure button: room control settings (#22)."""
        return RoomControlOptionsFlow()


class RoomControlOptionsFlow(config_entries.OptionsFlow):
    """Room control settings: a sensor and a target per zone, then tuning.

    Saved to the entry's options, zones keyed by zone id (see room_control's
    CONF_ keys). Field keys on the zones form carry the zone's name, because
    zone names come from the controller and can't be translated.
    """

    def __init__(self) -> None:
        self._zones: dict[str, dict[str, Any]] = {}
        self._labels: dict[int, str] = {}  # the zones form's labels, kept for the submit
        self._shown_targets: dict[int, float] = {}  # the targets it showed, to spot edits
        self._unedited: set[int] = set()  # zones whose target wasn't edited, resolved at save

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        return await self.async_step_zones()

    async def async_step_zones(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        client = self.hass.data.get(DOMAIN, {}).get(self.config_entry.entry_id)
        if client is None:
            # Zones come from the running client; there is none until setup succeeds.
            return self.async_abort(reason="not_loaded")

        if user_input is not None:
            # Reuse the labels the form was built with: names can arrive from
            # the controller between showing and saving (#36).
            # Note which targets were left as the form showed them. Those keep
            # the stored value, read when the options are saved: the number or
            # a schedule may change it while either page is open (#56, #59).
            # An edited target wins.
            self._zones = {}
            self._unedited = set()
            for zone_id, label in self._labels.items():
                target = user_input[f"{label} target"]
                if zone_id in self._shown_targets and float(target) == float(self._shown_targets[zone_id]):
                    self._unedited.add(zone_id)
                zone: dict[str, Any] = {CONF_TARGET: target}
                if user_input.get(f"{label} sensor"):
                    zone[CONF_SENSOR] = user_input[f"{label} sensor"]
                self._zones[str(zone_id)] = zone
            return await self.async_step_tuning()

        self._labels = zone_labels(client.groups_by_id)
        saved = config_from_options(self.config_entry.options).zones
        self._shown_targets = {}
        schema: dict[Any, Any] = {}
        for zone_id, label in self._labels.items():
            zone_settings = saved.get(zone_id, ZoneSettings())
            self._shown_targets[zone_id] = zone_settings.target
            # A suggested value, not a default, so the sensor can be cleared.
            schema[vol.Optional(f"{label} sensor", description={"suggested_value": zone_settings.sensor})] = (
                SENSOR_SELECTOR
            )
            schema[vol.Required(f"{label} target", default=zone_settings.target)] = TARGET_SELECTOR
        return self.async_show_form(step_id="zones", data_schema=vol.Schema(schema))

    async def async_step_tuning(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        if user_input is not None:
            stored = config_from_options(self.config_entry.options).zones
            for zone_id in self._unedited:
                self._zones[str(zone_id)][CONF_TARGET] = stored.get(zone_id, ZoneSettings()).target
            return self.async_create_entry(data={CONF_ZONES: self._zones, **user_input})

        settings = config_from_options(self.config_entry.options)
        values = _tuning_values(settings)
        schema: dict[Any, Any] = {}
        for key, (low, high, step) in TUNING_RANGES.items():
            schema[vol.Required(key, default=values[key])] = NumberSelector(
                NumberSelectorConfig(min=low, max=high, step=step, mode=NumberSelectorMode.BOX)
            )
            if key == "airflow_floor":
                schema[self._spill_marker(settings)] = self._spill_selector()
        return self.async_show_form(step_id="tuning", data_schema=vol.Schema(schema))

    def _spill_marker(self, settings: Settings) -> vol.Required:
        """The spill zone field (#93), on the saved zone while the controller
        still reports it, otherwise none."""
        saved = settings.spill_zone
        return vol.Required(CONF_SPILL_ZONE, default=str(saved) if saved in self._labels else SPILL_NONE)

    def _spill_selector(self) -> SelectSelector:
        """No spill zone, or any zone, controlled or not. Zone names come from
        the controller, so the options carry their own labels. "No spill
        zone" is shown from the translation strings; its label here is only
        the fallback the selector requires."""
        options = [{"value": SPILL_NONE, "label": "No spill zone"}] + [
            {"value": str(zone_id), "label": label} for zone_id, label in self._labels.items()
        ]
        return SelectSelector(SelectSelectorConfig(
            options=options, mode=SelectSelectorMode.DROPDOWN, translation_key=CONF_SPILL_ZONE))


def _tuning_values(settings: Settings) -> dict[str, float]:
    values = {key: getattr(settings.config, key) for key in TUNING_RANGES if key != CONF_MANUAL_HOLD}
    values[CONF_MANUAL_HOLD] = settings.manual_hold / 60  # the form is in minutes
    return values


class CannotConnect(HomeAssistantError):
    """Error to indicate we cannot connect."""


class NoUnits(HomeAssistantError):
    """Error to indicate there are no AC units found."""
