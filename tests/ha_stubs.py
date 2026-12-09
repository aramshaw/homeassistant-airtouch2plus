"""Minimal stand-ins for the Home Assistant modules the integration imports.

Home Assistant is not installed in CI or locally, so entity tests load these
instead. They cover only what the integration uses: enough to construct
entities and read their properties. Real behaviour (state writing, the
registries) is not simulated here; tests pass fakes where they need them.
"""
from __future__ import annotations

import enum
import sys
import types


def _module(name: str, **attrs) -> types.ModuleType:
    mod = types.ModuleType(name)
    mod.__dict__.update(attrs)
    sys.modules[name] = mod
    return mod


class _Entity:
    """Reads the `_attr_*` class attributes the way Home Assistant does."""

    hass = None

    def __getattr__(self, name: str):
        if name.startswith("_"):
            raise AttributeError(name)
        try:
            return object.__getattribute__(self, f"_attr_{name}")
        except AttributeError:
            raise AttributeError(name) from None

    def async_on_remove(self, func) -> None:
        pass

    def async_write_ha_state(self) -> None:
        pass


class FanEntityFeature(enum.IntFlag):
    SET_SPEED = 1
    TURN_OFF = 16
    TURN_ON = 32


class ClimateEntityFeature(enum.IntFlag):
    TARGET_TEMPERATURE = 1
    FAN_MODE = 8
    TURN_OFF = 128
    TURN_ON = 256


class HVACMode(enum.StrEnum):
    OFF = "off"
    HEAT = "heat"
    COOL = "cool"
    HEAT_COOL = "heat_cool"
    DRY = "dry"
    FAN_ONLY = "fan_only"


class SensorDeviceClass(enum.StrEnum):
    DURATION = "duration"
    TEMPERATURE = "temperature"


class BinarySensorDeviceClass(enum.StrEnum):
    CONNECTIVITY = "connectivity"


class SensorStateClass(enum.StrEnum):
    MEASUREMENT = "measurement"


class UnitOfTemperature(enum.StrEnum):
    CELSIUS = "°C"


class UnitOfTime(enum.StrEnum):
    SECONDS = "s"


class NumberMode(enum.StrEnum):
    AUTO = "auto"
    BOX = "box"
    SLIDER = "slider"


class Platform(enum.StrEnum):
    BINARY_SENSOR = "binary_sensor"
    CLIMATE = "climate"
    FAN = "fan"
    NUMBER = "number"
    SELECT = "select"
    SENSOR = "sensor"
    SWITCH = "switch"


class _RestoreEntity:
    """No last state or extra data unless a test sets `async_get_last_state`
    or `async_get_last_extra_data`."""

    async def async_added_to_hass(self) -> None:
        pass

    async def async_get_last_state(self):
        return None

    async def async_get_last_extra_data(self):
        return None


class ExtraStoredData:
    def as_dict(self) -> dict:
        raise NotImplementedError


class RestoredExtraData(ExtraStoredData):
    def __init__(self, json_dict: dict) -> None:
        self.json_dict = json_dict

    def as_dict(self) -> dict:
        return self.json_dict


class ConfigEntryNotReady(Exception):
    pass


class HomeAssistantError(Exception):
    pass


# voluptuous ships with Home Assistant, so it is stubbed with it. Markers keep
# their key, default and description the way voluptuous does: `default` is a
# factory, UNDEFINED when unset.
UNDEFINED = object()


class _Marker:
    def __init__(self, schema, default=UNDEFINED, description=None):
        self.schema = schema
        self.default = default if default is UNDEFINED else (lambda: default)
        self.description = description

    def __str__(self):
        return str(self.schema)

    def __hash__(self):
        return hash(self.schema)

    def __eq__(self, other):
        return self.schema == getattr(other, "schema", other)


class Required(_Marker):
    pass


class Optional(_Marker):
    pass


class Schema:
    def __init__(self, schema):
        self.schema = schema

    def __call__(self, data):
        return data


class _Flow:
    """The FlowHandler methods the integration calls. Each returns the result
    dict Home Assistant's flow manager would see."""

    hass = None

    def async_show_form(self, *, step_id, data_schema=None, errors=None, description_placeholders=None):
        return {"type": "form", "step_id": step_id, "data_schema": data_schema,
                "errors": errors, "description_placeholders": description_placeholders}

    def async_abort(self, *, reason):
        return {"type": "abort", "reason": reason}


class ConfigFlow(_Flow):
    def __init_subclass__(cls, domain=None, **kwargs):
        super().__init_subclass__(**kwargs)
        cls.domain = domain

    def async_create_entry(self, *, title, data):
        return {"type": "create_entry", "title": title, "data": data}


class OptionsFlow(_Flow):
    """`config_entry` is looked up from `handler` (the entry id), as in HA."""

    handler = None

    @property
    def config_entry(self):
        return self.hass.config_entries.async_get_known_entry(self.handler)

    def async_create_entry(self, *, data, title=""):
        """In an options flow, `data` becomes the entry's options."""
        return {"type": "create_entry", "title": title, "data": data}


class _Selector:
    def __init__(self, config=None):
        self.config = config or {}


class NumberSelectorMode(enum.StrEnum):
    BOX = "box"
    SLIDER = "slider"


class SelectSelectorMode(enum.StrEnum):
    DROPDOWN = "dropdown"
    LIST = "list"


def install() -> None:
    """Register the stand-ins, unless the real Home Assistant is importable."""
    try:
        import homeassistant  # noqa: F401

        return
    except ImportError:
        pass

    _module("homeassistant")
    _module("homeassistant.components")
    _module("homeassistant.components.binary_sensor",
            BinarySensorEntity=type("BinarySensorEntity", (_Entity,), {}),
            BinarySensorDeviceClass=BinarySensorDeviceClass)
    _module("homeassistant.components.climate", ClimateEntity=type("ClimateEntity", (_Entity,), {}),
            ClimateEntityFeature=ClimateEntityFeature, HVACMode=HVACMode,
            FAN_AUTO="auto", FAN_DIFFUSE="diffuse", FAN_LOW="low", FAN_MEDIUM="medium",
            FAN_HIGH="high", FAN_FOCUS="focus", FAN_TOP="top")
    _module("homeassistant.components.fan", FanEntity=type("FanEntity", (_Entity,), {}),
            FanEntityFeature=FanEntityFeature)
    _module("homeassistant.components.number", NumberEntity=type("NumberEntity", (_Entity,), {}),
            NumberMode=NumberMode)
    _module("homeassistant.components.sensor", SensorEntity=type("SensorEntity", (_Entity,), {}),
            SensorDeviceClass=SensorDeviceClass, SensorStateClass=SensorStateClass)
    _module("homeassistant.components.select", SelectEntity=type("SelectEntity", (_Entity,), {}))
    _module("homeassistant.components.switch", SwitchEntity=type("SwitchEntity", (_Entity,), {}))
    _module("homeassistant.config_entries", ConfigEntry=object, ConfigFlow=ConfigFlow,
            OptionsFlow=OptionsFlow)
    _module("homeassistant.const", ATTR_TEMPERATURE="temperature", CONF_HOST="host", PERCENTAGE="%",
            PRECISION_TENTHS=0.1, PRECISION_WHOLE=1.0, Platform=Platform, STATE_ON="on",
            UnitOfTemperature=UnitOfTemperature, UnitOfTime=UnitOfTime)
    _module("homeassistant.core", HomeAssistant=object, callback=lambda func: func)
    _module("homeassistant.data_entry_flow", FlowResult=dict)
    _module("homeassistant.exceptions", ConfigEntryNotReady=ConfigEntryNotReady,
            HomeAssistantError=HomeAssistantError)
    _module("homeassistant.helpers")
    _module("homeassistant.helpers.selector",
            EntitySelector=type("EntitySelector", (_Selector,), {}), EntitySelectorConfig=dict,
            NumberSelector=type("NumberSelector", (_Selector,), {}), NumberSelectorConfig=dict,
            NumberSelectorMode=NumberSelectorMode,
            SelectSelector=type("SelectSelector", (_Selector,), {}), SelectSelectorConfig=dict,
            SelectSelectorMode=SelectSelectorMode)
    _module("voluptuous", Optional=Optional, Required=Required, Schema=Schema, UNDEFINED=UNDEFINED)
    _module("homeassistant.helpers.device_registry", async_get=lambda hass: None)
    _module("homeassistant.helpers.entity", DeviceInfo=dict)
    _module("homeassistant.helpers.entity_registry", async_get=lambda hass: None,
            async_entries_for_device=lambda *a, **k: [],
            async_entries_for_config_entry=lambda *a, **k: [])
    _module("homeassistant.helpers.entity_platform", AddEntitiesCallback=object)
    _module("homeassistant.helpers.restore_state", RestoreEntity=_RestoreEntity,
            ExtraStoredData=ExtraStoredData, RestoredExtraData=RestoredExtraData)
    # Each returns its unsubscribe callable, as in HA.
    _module("homeassistant.helpers.event",
            async_track_time_interval=lambda *a, **k: (lambda: None),
            async_track_state_change_event=lambda *a, **k: (lambda: None))
